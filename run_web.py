#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

# ============================================================================
# RUN_WEB.PY - WEB INTERFACE LAUNCHER
# ============================================================================
#
# ARCHITECTURE ROLE: User Interface Layer - Web Application Launcher
#
# This launcher script provides the entry point for the web-based user interface,
# coordinating Flask server startup and browser integration for cross-platform
# web-based game access.
#
# KEY RESPONSIBILITIES:
# - Web interface process management and startup coordination
# - Automatic browser launching for seamless user experience
# - Cross-platform compatibility for web server deployment
# - Integration with Flask + SocketIO web interface architecture
# - Error handling and graceful startup failure management
#

"""
Launcher script for the NeverEndingQuest web interface.
This script starts the Flask server and automatically opens the browser.
"""
import subprocess
import sys
import os
import time
import argparse
import shutil
import tempfile
from contextlib import suppress
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

# #1682: an operator's --provider-gateway is read from argv only, before any
# other parsing and before a frozen child is dispatched.
if __name__ == "__main__":
    from utils.provider_gateway import take_from_argv
    take_from_argv(sys.argv)

# #1681: a frozen build starts its script children (the provider child,
# combat_builder, monster_builder) as [sys.executable, <script>.py, ...];
# they run here as their bundled modules, before anything is printed.
if getattr(sys, "frozen", False) and __name__ == "__main__":
    from utils.frozen_dispatch import run_frozen_script
    if run_frozen_script(sys.argv):
        sys.exit(0)


_AUTO_NPM = object()


class _BundleReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("src"):
            self.paths.append(attrs["src"])
        if tag == "link" and attrs.get("rel") in {"stylesheet", "modulepreload"}:
            if attrs.get("href"):
                self.paths.append(attrs["href"])


def _react_bundle_is_usable(dist):
    """Check actual entry dependencies, not just the presence of an HTML shell."""
    dist = Path(dist).resolve()
    try:
        parser = _BundleReferences()
        parser.feed((dist / "index.html").read_text(encoding="utf-8"))
        if not parser.paths:
            return False
        for reference in parser.paths:
            url = urlsplit(reference)
            if url.scheme or url.netloc:
                continue
            path = unquote(url.path)
            if path.startswith("/play/"):
                path = path[len("/play/"):]
            elif path.startswith("/"):
                return False
            target = (dist / path).resolve()
            if dist not in target.parents or not target.is_file():
                return False
        return True
    except (OSError, ValueError):
        return False


def _replace_frontend_file(source, target):
    """Sharing violations are busy, not a failed installation (#193 B2).

    The wait is shown once, then once every 10 seconds (#826).
    """
    started = next_report = None
    while True:
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in {32, 33}:
                raise
            now = time.monotonic()
            if started is None:
                started, next_report = now, now + 10
                print("[SETUP] Waiting for the browser files to become available...")
            elif now >= next_report:
                next_report = now + 10
                print(
                    "[SETUP] Still waiting for the browser files (%d s); "
                    "another program is using them." % (now - started)
                )
            time.sleep(0.25)


def _publish_react_build(built, dist):
    """Publish dependencies first and index last; retain the previous shell on error."""
    built, dist = Path(built), Path(dist)
    if not _react_bundle_is_usable(built):
        raise ValueError("React build is incomplete; an entry dependency is missing")
    dist.mkdir(parents=True, exist_ok=True)
    originals = {}
    files = [p for p in built.rglob("*") if p.is_file() and p != built / "index.html"]
    files.append(built / "index.html")
    try:
        for source in files:
            target = dist / source.relative_to(built)
            target.parent.mkdir(parents=True, exist_ok=True)
            originals[target] = None
            if target.exists():
                previous = built.parent / 'previous' / source.relative_to(built)
                previous.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, previous)
                originals[target] = previous
            _replace_frontend_file(source, target)
    except BaseException:
        # No game state is touched. Roll back only files this publication replaced.
        for target in reversed(originals):
            rollback = built / target.relative_to(dist)
            # os.replace consumes its source only on success. Inspect that fact
            # even if Ctrl+C arrived between replacement and Python bookkeeping.
            # A failed/locked unchanged destination must not block restoration.
            if rollback.exists():
                continue
            previous = originals[target]
            if previous is None:
                target.unlink(missing_ok=True)
            else:
                _replace_frontend_file(previous, target)
        raise


def _react_build_is_current(frontend_dir, shipped=False):
    """Return True when the compiled React entry point is newer than its inputs.

    ``shipped`` (#1710, the operator's --shipped-frontend) trusts a usable
    dist as a frozen build does."""
    frontend_dir = Path(frontend_dir)
    index = frontend_dir / "dist" / "index.html"
    if not _react_bundle_is_usable(frontend_dir / "dist"):
        return False
    if getattr(sys, "frozen", False) or shipped:
        # #1681: a packaged build ships dist without its sources, and copying
        # or installing it resets file times; the shipped dist is the build.
        # #1710: so does a hosted install started with --shipped-frontend.
        return True

    build_time = index.stat().st_mtime
    input_paths = [
        frontend_dir / "src",
        frontend_dir / "public",
        frontend_dir / "index.html",
        frontend_dir / "package.json",
        frontend_dir / "package-lock.json",
        frontend_dir / "vite.config.ts",
        frontend_dir / "tsconfig.json",
        frontend_dir / "tsconfig.app.json",
        frontend_dir / "tsconfig.node.json",
        # main.tsx imports this shared presentation source from outside src.
        # Watch the exact build dependency, not static media/toolkit-only files.
        frontend_dir.parent / "static" / "css" / "ember-tokens.css",
    ]
    for input_path in input_paths:
        files = input_path.rglob("*") if input_path.is_dir() else [input_path]
        if any(path.is_file() and path.stat().st_mtime > build_time for path in files):
            return False
    return True


def check_frontend_tools(repo_root=None):
    """Let npm validate this checkout's complete locked engine contract, offline."""
    repo_root = Path(repo_root or Path(__file__).resolve().parent)
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        print("[SETUP] Node.js and npm are required to build React.")
        return False
    try:
        for command in ([node, "--version"], [npm, "--version"]):
            if subprocess.run(command).returncode:
                return False
        # No package downloads, scripts, lockfile edits or node_modules changes.
        result = subprocess.run(
            [npm, "ci", "--dry-run", "--ignore-scripts", "--engine-strict",
             "--offline", "--no-audit", "--include=dev"],
            cwd=repo_root / "web" / "frontend",
        )
        if result.returncode:
            print("[SETUP] This checkout's frontend dependency check failed. See npm's error above.")
            print("For an unsupported engine, install Node.js LTS from https://nodejs.org/en/download.")
            return False
        return True
    except OSError as exc:
        print(f"[SETUP] Cannot run Node.js/npm: {exc}")
        return False


def ensure_react_frontend(repo_root=None, npm_command=_AUTO_NPM, runner=subprocess.run,
                          shipped=False, *, npm_timeout=None):
    """Build the React player when missing/stale; return whether it is usable.

    With ``shipped`` (#1710) the shipped dist is the player: it is never built,
    so nothing is written into a read-only install."""
    repo_root = Path(repo_root or Path(__file__).resolve().parent)
    frontend_dir = repo_root / "web" / "frontend"
    if _react_build_is_current(frontend_dir, shipped=shipped):
        print("[OK] React player is already built")
        return True
    if shipped:
        print("\n[WARNING] The shipped web player (web/frontend/dist) is missing or incomplete;")
        print("--shipped-frontend never builds it. Ship a complete dist with this install.\n")
        return False

    if npm_command is _AUTO_NPM:
        npm_command = shutil.which("npm")
    if not npm_command:
        print("\n[WARNING] The React player needs to be built, but npm was not found.")
        print("Install Node.js LTS from https://nodejs.org/ and run the game again.")
        print("Or explicitly run: python run_web.py --ui legacy\n")
        return False

    print("\n[SETUP] Preparing the React player (first launch or frontend update)...")
    workspace = None
    try:
        workspace = tempfile.TemporaryDirectory(prefix=".react-build-", dir=frontend_dir)
        built = Path(workspace.name) / "dist"
        commands = (
            [npm_command, "ci", "--engine-strict", "--include=dev"],
            [npm_command, "run", "build", "--", "--outDir", str(built)],
        )
        deadline = None if npm_timeout is None else time.monotonic() + npm_timeout
        for command in commands:
            if deadline is None:
                result = runner(command, cwd=frontend_dir)
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                result = subprocess.Popen(command, cwd=frontend_dir)
                try:
                    result.wait(timeout=max(0, deadline - time.monotonic()))
                except BaseException as exc:
                    with suppress(OSError):
                        result.kill()
                    with suppress(OSError, subprocess.TimeoutExpired):
                        result.wait(timeout=5)
                    if not isinstance(exc, subprocess.TimeoutExpired):
                        raise
                    return False
            if result.returncode != 0:
                print(f"[WARNING] Frontend setup failed: {' '.join(command)}")
                print("Review the error above, repair the dependency or build problem, then retry.")
                print("Or explicitly run: python run_web.py --ui legacy")
                return False
        if deadline is not None and time.monotonic() >= deadline:
            return False
        _publish_react_build(built, frontend_dir / "dist")
        print("[OK] React player built and verified\n")
        return True
    except (OSError, ValueError) as exc:
        print(f"[WARNING] React preparation failed: {exc}")
        print("Retry setup, or explicitly run: python run_web.py --ui legacy")
        return False
    finally:
        try:
            if workspace is not None:
                workspace.cleanup()
        except OSError as exc:
            print(f"[WARNING] Temporary React build cleanup: {exc}")


def select_ui(requested, react_available, input_fn=input):
    """Legacy requires explicit consent; unavailable React is a setup outcome."""
    if requested == "legacy":
        return "legacy"
    if requested == "choose":
        print("[INFO] --ui choose now opens React. Use --ui legacy to request legacy.")
    return "react" if react_available else None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Launch the NeverEndingQuest web interface")
    parser.add_argument(
        "--ui",
        choices=("react", "legacy", "choose"),
        default="react",
        help="interface to open (default: react; --ui legacy explicitly selects legacy)",
    )
    parser.add_argument("--toolkit", action="store_true", help="open the module toolkit without building the player")
    parser.add_argument("--prepare-frontend", action="store_true", help="prepare React assets without starting a game")
    parser.add_argument("--check-frontend-tools", action="store_true", help="check Node/npm against locked dependencies without installing")
    parser.add_argument("--frontend-ready", action="store_true", help="check current React assets without requiring Node/npm")
    parser.add_argument("--shipped-frontend", action="store_true",
                        help="trust the web player shipped in web/frontend/dist: no file-time check, never build it "
                             "(hosted installs)")
    parser.add_argument("--data-dir", default=None,
                        help="keep saves, modules and settings in this folder (same as env NEQ_DATA_DIR)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    ports = parser.add_mutually_exclusive_group()
    ports.add_argument("--port", type=int, default=None,
                       help="serve on this port (0 = any free port); prints NEQ_PORT=<n> and writes run/port")
    ports.add_argument("--port-or-free", type=int, default=None, metavar="N",
                       help="serve on port N, or on a free port if N is taken; prints NEQ_PORT=<n> and writes run/port")
    parser.add_argument("--serve", action="store_true",
                        help="run the server in this process instead of a restarting child (desktop shell, frozen builds)")
    return parser.parse_args(argv)


def bind_for_args(args, root=None):
    """Bind first, then serve (#1681, #1682): with --port or --port-or-free, bind the
    socket now, write <data root>/run/port and print NEQ_PORT=<n>; otherwise None."""
    if args.port is None and args.port_or_free is None:
        return None
    from utils.local_server import bind_listen, clear_port_file, write_port_file
    root = root or os.environ.get("NEQ_DATA_DIR") or os.getcwd()
    clear_port_file(root)
    if args.port is not None:
        sock = bind_listen(args.port)
    else:
        sock = bind_listen(args.port_or_free, or_free=True)
    port = sock.getsockname()[1]
    write_port_file(port, root)
    print(f"NEQ_PORT={port}", flush=True)
    return sock

def create_default_party_tracker():
    """Create a default party_tracker.json if it doesn't exist"""
    if not os.path.exists('party_tracker.json'):
        default_tracker = {}
        
        try:
            import json
            with open('party_tracker.json', 'w', encoding='utf-8') as f:
                json.dump(default_tracker, f, indent=2, ensure_ascii=False)
            print("[INFO] Created default party_tracker.json for first-time setup")
            return True
        except Exception as e:
            print(f"[ERROR] Could not create party_tracker.json: {e}")
            return False
    return True

def load_config():
    """Import config.py; a file that cannot be read is one plain message."""
    try:
        import config
        return config
    except Exception as exc:
        line = getattr(exc, "lineno", None)
        where = f" at line {line}" if line else ""
        print(f"[SYSTEM] config.py could not be read{where} ({type(exc).__name__}). "
              "Fix it, or rename it and run again to start from a fresh copy of config_template.py.")
        return None


def provider_credential_found(config):
    """True when some provider can play: a key in config.py, one saved from Settings, or a Local server.

    The web game reads keys only from config.py and the Settings store, never
    from environment variables, so those are not counted.
    """
    def real(value, placeholder):
        return isinstance(value, str) and value.strip() not in ("", placeholder)

    if real(getattr(config, "OPENAI_API_KEY", ""), "your_openai_api_key_here"):
        return True
    if real(getattr(config, "GEMINI_API_KEY", ""), "your_gemini_api_key_here"):
        return True
    if real(getattr(config, "CLAUDE_API_KEY", ""), "your_claude_api_key_here"):
        return True
    try:
        import model_config
        if model_config._load_user_settings().get("model_provider") == "lmstudio":
            return True
        return (model_config.has_openai_key() or model_config.has_gemini_key()
                or model_config.has_claude_key())
    except Exception:
        return False


def main(ui="react", toolkit=False, args=None, bound_socket=None):
    # Check if config.py exists first
    if not os.path.exists('config.py'):
        print("[D20] Welcome to NeverEndingQuest! [D20]")
        print("\nFirst-time setup detected...")
        
        try:
            # Copy config_template.py to config.py and keep running (#1399 G5):
            # the browser's Settings panel takes the key from here. The
            # template's placeholder key is kept; no environment value is
            # written into the file.
            shutil.copy('config_template.py', 'config.py')
            try:
                os.chmod('config.py', 0o600)
            except OSError:
                pass
            print("\n[OK] Created config.py from template")
        except Exception as e:
            print(f"[ERROR] Failed to create config.py: {e}")
            print("Please manually copy config_template.py to config.py")
            from utils.local_server import prompts_allowed
            if prompts_allowed():
                input("\nPress Enter to exit...")
                return
            return 1
    
    config = load_config()
    if config is None:
        return 1

    # DISABLED FOR DEBUGGING - Create default party_tracker.json if it doesn't exist
    # if not create_default_party_tracker():
    #     print("[WARNING] Could not create party_tracker.json - some features may not work")
    
    # Initialize all required directories
    required_dirs = [
        "modules/conversation_history",
        "modules/campaign_archives", 
        "modules/campaign_summaries",
        "modules/backups",
        "modules/logs",
        "save_games",
        "characters",
        "combat_logs"
    ]
    
    for dir_path in required_dirs:
        if not os.path.exists(dir_path):
            os.makedirs(dir_path, exist_ok=True)

    # An explicit legacy launch must not require Node.js or spend time building React.
    shipped = args is not None and args.shipped_frontend
    react_available = False if ui == "legacy" or toolkit else ensure_react_frontend(shipped=shipped)
    selected_ui = "react" if toolkit else select_ui(ui, react_available)
    if selected_ui is None:
        print("[SETUP] React is not ready. No game was started; your saves are unchanged.")
        return 1
    if not toolkit and not provider_credential_found(config):
        print("[SYSTEM] No AI key yet. Press New Game in the browser and the game will ask for your "
              "OpenAI key in Settings (the gear icon).")
    start_path = "/toolkit" if toolkit else ("/play/" if selected_ui == "react" else "/")
    
    print("Launching NeverEndingQuest Web Interface...")
    port = getattr(config, 'WEB_PORT', 8357)
    if bound_socket is not None:
        port = bound_socket.getsockname()[1]
    print(f"Starting the {selected_ui.title()} player")
    print(f"The browser should open automatically. If not, navigate to http://localhost:{port}{start_path}")
    
    if args is not None and args.serve:
        # #1681/#1682 (E1): one interpreter per world. A Load or Reset still
        # ends this process with exit 0; the launcher starts it again.
        import web.web_interface as web_server
        web_server._hero_launch = getattr(args, 'hero_launch', None)
        web_server.serve(selected_ui, toolkit, no_browser=args.no_browser, bound_socket=bound_socket)
        return 0

    from utils.hero_slots import local_selection_allowed
    managed = not toolkit and local_selection_allowed()
    switching = False
    # Run the web interface with restart capability
    while True:
        try:
            # Run the web interface and capture the return code
            child_env = os.environ.copy()
            child_env.pop("NEQ_START_PATH", None)
            child_env["NEQ_MANAGED_GAME"] = "1" if managed else "0"
            child_env["NEQ_SWITCH_HERO"] = "1" if switching else "0"
            server_script = "web/web_interface.py"
            if os.environ.get("NEQ_DATA_DIR"):
                # The working directory is the data root; the server stays in the install folder.
                server_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "web_interface.py")
            command = [sys.executable, server_script, "--ui", selected_ui]
            if toolkit:
                command.append("--toolkit")
            if args is not None:
                if args.no_browser:
                    command.append("--no-browser")
                if args.port is not None:
                    command += ["--port", str(args.port)]
                if args.port_or_free is not None:
                    command += ["--port-or-free", str(args.port_or_free)]
                if args.shipped_frontend:
                    # #1710: the child checks the player again at boot.
                    command.append("--shipped-frontend")
            from utils.provider_gateway import child_argv
            result = subprocess.run(child_argv(command), env=child_env)  # #1682
            
            if managed and result.returncode == 75:
                switching = True
                continue
            if switching and result.returncode != 0:
                # One recovery launch. An uncommitted change is aborted at boot.
                switching = False
                continue
            switching = False
            # Check if it was a planned restart (exit code 0)
            if result.returncode == 0:
                print("\n[RESTART] Server shutdown detected. Restarting in 2 seconds...")
                time.sleep(2)
                print("[RESTART] Starting server again...")
                continue
            else:
                # Non-zero exit code means an error occurred
                print(f"\n[ERROR] Server exited with code {result.returncode}")
                break
                
        except KeyboardInterrupt:
            print("\nShutting down NeverEndingQuest Web Interface...")
            break
        except Exception as e:
            print(f"Error: {e}")
            sys.exit(1)

if __name__ == "__main__":
    args = parse_args()
    if args.frontend_ready:
        sys.exit(0 if _react_build_is_current(Path(__file__).resolve().parent / "web/frontend",
                                              shipped=args.shipped_frontend) else 1)
    if args.check_frontend_tools:
        sys.exit(0 if check_frontend_tools() else 1)
    if args.prepare_frontend:
        sys.exit(0 if ensure_react_frontend(shipped=args.shipped_frontend) else 1)
    # #1920: an engine that cannot run on this machine stops the start here, before any game or model call.
    from core.nql.apply import require_engine
    require_engine(desktop_status=os.environ.get("NEQ_DESKTOP") == "1")
    # #1681/#1682: a data root (--data-dir or NEQ_DATA_DIR) holds this player's
    # state; seed or refresh it, then run from it. Unset: nothing changes.
    from utils.data_root import enter_data_root, prepare_data_root, resolve_data_root
    from utils.local_server import (EmptyLocalToken, UPDATES_THROUGH_APP, desktop_mode,
                                    local_token, prompts_allowed)
    try:
        launch_token = local_token()
    except EmptyLocalToken as exc:
        print(f"[SECURITY] {exc}")
        sys.exit(2)
    if getattr(sys, "frozen", False) or launch_token:
        # #1681: a frozen build or a launcher (desktop shell, world supervisor)
        # gets one process that serves in-process and ends with exit 0 on a
        # Load, Reset or /shutdown; the launcher, not run_web, starts it again.
        args.serve = True
    data_root = resolve_data_root(args.data_dir)
    # --serve: bind first, so NEQ_PORT=<n> is the first line a launcher reads.
    bound_socket = bind_for_args(args, root=data_root) if args.serve else None
    if args.serve and desktop_mode() and not args.toolkit and data_root is not None:
        from utils.hero_slots import local_selection_allowed
        if local_selection_allowed():
            from utils.hero_launch import HeroLaunch
            Path(data_root).mkdir(parents=True, exist_ok=True)
            args.hero_launch = HeroLaunch(data_root, os.environ.pop("NEQ_SWITCH_HERO", None) == "1")
    launch = getattr(args, "hero_launch", None)
    if data_root is not None and (not launch or launch.path == launch.slots.original):
        prepare_data_root(data_root)
        enter_data_root(data_root)
        from utils.shipped_modules import launch_reset
        launch_reset()
        print(f"[SETUP] Data folder: {data_root}")
    # Check for updates before starting
    try:
        from utils.version_checker import check_for_updates, get_local_version
        if desktop_mode():
            # The desktop app delivers updates itself; no GitHub check here.
            status, local_ver, remote_ver, message = "desktop", get_local_version(), None, UPDATES_THROUGH_APP
        else:
            status, local_ver, remote_ver, message = check_for_updates(silent=True)

        print(f"\nNeverEndingQuest v{local_ver}")

        if status == 'update_available':
            print(f"\n{'='*60}")
            print(f"  UPDATE AVAILABLE: v{local_ver} -> v{remote_ver}")
            print(f"{'='*60}")
            print("\nA new version is available!")
            if desktop_mode():
                print(f"  {UPDATES_THROUGH_APP}")
            else:
                print("\nTo update:")
                print("  1. Close the game")
                print("  2. Run: git pull")
                print("  3. Run: pip install -r requirements.txt (or venv\\Scripts\\activate then pip install)")
                print("  4. Restart the game")
            print()
            if prompts_allowed():
                input("Press Enter to continue with current version...")

    except Exception as e:
        print(f"[VERSION_CHECK] Could not check for updates: {e}")

    sys.exit(main(args.ui, toolkit=args.toolkit, args=args, bound_socket=bound_socket))
