# NeverEndingQuest

NeverEndingQuest is a never-ending adventure. You make a character, step into a world, and an AI dungeon
master tells your story. Talk to it as you would to a person running a game: ask where you can go, bargain
with an innkeeper, pick a fight or talk your way out of one. When one adventure ends, the next begins, with
your party, your gear and your history kept.

What makes the story hold up is that it plays by the rules. The game is built on the
[Firelight Engine](https://github.com/MoonlightByte/firelight), a compiled rules engine by Eternal Tavern.
The dungeon master tells the story; the engine keeps it accurate: dice, totals, hit points, inventory,
conditions, spell slots and the clock, by the SRD 5.2.1 rules for 5th edition play. On everything the
engine covers, the model never decides a rule: when it gets one wrong, the engine refuses and the model
tries again. So a hit is a hit, your gold is your gold, and what happened yesterday still happened today.

Play with a hosted model (OpenAI or Gemini), or on your own graphics card with
[Firelight DM](#play-locally-firelight-dm), the local model made for the engine.

## Windows: download the app

Download `NeverEndingQuest-Setup-1.2.16.exe` from the
[latest release](https://github.com/MoonlightByte/NeverEndingQuest/releases/latest) and run it.
It installs for your user only (no admin prompt) and keeps your saves in `%APPDATA%\NeverEndingQuest`,
also when you uninstall it.

**Why you see warnings:** the installer is not code-signed yet, so Microsoft Defender SmartScreen does not
recognise it. In Edge, the download is held first:

1. Edge's downloads list says the file "isn't commonly downloaded". Choose **More actions** (**...**), then **Keep**.
2. Edge then shows a second box, "Microsoft Defender SmartScreen couldn't verify if this file is safe". Open the
   arrow next to **Delete** and choose **Keep anyway**.

Other browsers may hold the download with their own warning; choose their option to keep the file.

When you open the downloaded file, Setup may start straight away, or Windows may first show a purple "Windows
protected your PC" box ("Microsoft Defender SmartScreen prevented an unrecognized app from starting..."). If
that box appears:

1. Choose **More info**. The box now shows the file name you downloaded and "Publisher: Unknown publisher".
2. Choose **Run anyway**.

![The SmartScreen box after More info, with Run anyway](docs/images/windows-smartscreen-run-anyway.png)

Windows asks only the first time you run that downloaded file. Updates after that come through the app: it
offers a new version on the start screen or after a save, and installs it quietly after you quit. Installing
takes a minute or two, and the app reopens by itself when you chose Update and restart.

## Quickstart (about 10 minutes)

You need a Windows or Linux computer with an x86-64 processor (the rules engine is built for
those two only; on another machine the game stops at start and says so), Python 3.9 or newer,
Git, Node.js LTS ([nodejs.org](https://nodejs.org/)),
and an OpenAI API key ([platform.openai.com/api-keys](https://platform.openai.com/api-keys)).

**Linux (x86-64)**
```bash
git clone https://github.com/MoonlightByte/NeverEndingQuest.git
cd NeverEndingQuest
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python run_web.py
```

**Windows (Command Prompt)**
```bat
git clone https://github.com/MoonlightByte/NeverEndingQuest.git
cd NeverEndingQuest
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python run_web.py
```

**Your key:** the first `python run_web.py` creates `config.py` for you. Press
**New Game** and the game opens **Settings** (the gear icon) to ask for your OpenAI
key, checks it once, and carries on. Optional: put the key on the `OPENAI_API_KEY`
line of `config.py` instead. Never commit `config.py`. Gemini and local servers
(LM Studio, Ollama) are chosen in the same Settings panel; see [AI Provider Setup](#ai-provider-setup).

**First screen:** the first launch builds the browser player (a minute or so),
then opens `http://localhost:8357/play/`. Press **New Game** at the top. The game
welcomes you, offers the adventures, and then walks you through creating your
character.

Next time, run `python run_web.py` again from the same folder, with the venv
activated. Windows users can instead use the
[one-click installer](#-one-click-windows-installer-recommended).

## Help build NeverEndingQuest

Find current opportunities, offer a hand, and pick up contributor guidance on
[NeverEndingQuest's GitMeUp page](https://gitmeup.com/projects/neverendingquest-381865#help).
Testing, documentation, design and code contributions are welcome. Read
[GITMEUP.md](GITMEUP.md) and the applicable repository instructions before starting;
code review and merging stay on GitHub.


## Launch the game: React by default

After installation, run these commands from your game folder with its Python
environment activated:

- **React player (default):** `python run_web.py`
- **Legacy player (explicit opt-in):** `python run_web.py --ui legacy`

For Windows installer users, run `launch_game.bat` for React, or
`launch_game.bat --ui legacy` for legacy.

Both interfaces open in your browser. React is selected automatically; there is
no interface-selection prompt and no automatic fallback to legacy. If React needs
setup or repair, follow the launcher's instructions, or explicitly run legacy.
Node.js/npm are needed to build or rebuild React, not to run an already-current
build or the legacy player. See [Quick Start](#quick-start) for installation.

**Version 1.2.16**

## Rules first: the Firelight Engine

At its heart NeverEndingQuest is a rules-based game, not just a continuing
narration. Attacks, damage, hit points, inventory, conditions and the clock are typed
game mechanics. A compiled rules engine decides most of them by the SRD 5.2.1
rules ([what it covers today](#the-rules-engine)), and the AI Dungeon Master
narrates what the engine decided.

A language model cannot keep those books by itself: over a long game it forgets
numbers and drifts from the rules. Holding the rules steady needed an engine of
its own, so we created one.

We are now sharing that engine with anyone who wants to build on it:
**Firelight Engine v0.1.0, by Eternal Tavern**, public at
[github.com/MoonlightByte/firelight](https://github.com/MoonlightByte/firelight)
under the Fair Source License 1.0, which becomes the Apache License 2.0 five years
after first publication. NeverEndingQuest ships it in `bin/` as `firelight-apply`
(`firelight-apply.exe` on Windows). To build on it, start with the engine's
[README](https://github.com/MoonlightByte/firelight#readme) and its
[protocol](https://github.com/MoonlightByte/firelight/blob/main/docs/PROTOCOL.md).

The Dungeon Master declares what happens; the engine applies the SRD rules, keeps the
books and journals every change. See [The Rules Engine](#the-rules-engine) for what it
covers today and what is still moving.

**React player and your choice of model** - The component-based React player
is now the default; the established legacy player remains an explicit launch option.
Run the game with the current
cost-optimized OpenAI GPT-5.x models (the default), the stable GPT-4.1
baseline (one toggle away), Gemini, or an OpenAI-compatible local or remote
server, such as LM Studio with [Firelight DM](#play-locally-firelight-dm).

---

## 🎮 Get Started | 💬 Join the Community

**Ready to play?** → [Quick Start Guide](#quick-start) | [Download Windows Installer](https://raw.githubusercontent.com/MoonlightByte/NeverEndingQuest/main/install_neverendingquest_windows.bat) *(Right-click → Save As)*

**Need help or want to share your adventures?** → [r/NeverEndingQuest on Reddit](https://www.reddit.com/r/NeverEndingQuest/)

**Report bugs or request features** → [GitHub Issues](https://github.com/MoonlightByte/NeverEndingQuest/issues)

---

## Table of Contents

- [Quick Start](#quick-start)
- [Play locally: Firelight DM](#play-locally-firelight-dm)
- [Key Features](#key-features)
- [The Rules Engine](#the-rules-engine)
- [Module Toolkit](#module-toolkit)
- [Installation](#installation)
- [How It Overcomes AI Limitations](#how-it-overcomes-ai-limitations)
- [Advanced Token Compression System](#advanced-token-compression-system)
- [Game Features](#game-features)
- [Technical Architecture](#technical-architecture)
- [Advanced Features](#advanced-features)
- [Usage Examples](#usage-examples)
- [Project Structure](#project-structure)
- [Configuration](#configuration)
- [Community Module Safety](#community-module-safety)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [License](#license)
- [Recent Updates](#recent-updates)

## Quick Start

### 🎯 One-Click Windows Installer (Recommended)

**For non-technical users on Windows:**

1. **Download the installer**: [install_neverendingquest_windows.bat](https://raw.githubusercontent.com/MoonlightByte/NeverEndingQuest/main/install_neverendingquest_windows.bat)
   - **Right-click the link** and select **"Save link as..."** or **"Save target as..."**
   - Save the `.bat` file to your computer (e.g., Downloads folder)
2. **Run the installer**: Double-click the `.bat` file
3. **Choose whether to add an OpenAI API key**: Enter one in the popup, or skip
   it and configure a provider later from the in-game Settings panel
4. **Launch the game**: Run `launch_game.bat` in the `NeverEndingQuest` folder

The installer automatically:
- ✅ Checks Python/Git and offers Node.js LTS installation with your consent
- ✅ Clones the repository to a `NeverEndingQuest` folder
- ✅ Creates a virtual environment
- ✅ Installs all dependencies
- ✅ Creates the local configuration and offers an optional OpenAI-key dialog
- ✅ Builds React and creates a React-default `launch_game.bat`; explicit legacy remains available

**To restart the game later:**
- Run `launch_game.bat` in the `NeverEndingQuest` installation folder

---

### 🛠️ Manual Installation

The launcher handles React setup automatically after the Python environment is
ready:

1. **Install Python dependencies**: `pip install -r requirements.txt`
2. **Install Node.js LTS**: Required only for the React player; it includes `npm`
3. **Create local configuration**: Copy `config_template.py` to `config.py`
4. **Launch React**: Run `python run_web.py`
5. **Choose an AI provider**: Open **Settings → AI Provider** in either player
6. **Start your adventure**: The game guides you through character creation and module selection

### Additional Launch Options

- **React Player (default)**: `python run_web.py` or `python run_web.py --ui react`
- **Explicit Legacy Player**: `python run_web.py --ui legacy`
- **Old shortcuts**: `--ui choose` is a deprecated React alias, without a selection menu
- **Module Toolkit**: `python launch_toolkit.py` - Opens directly to the module creation interface
- **Terminal Mode**: `python main.py` - Classic text-based interface (limited features)

The launcher installs locked frontend dependencies and builds missing, incomplete,
or outdated React assets. A current usable build needs no Node.js/npm. Failed
preparation preserves the previous published bundle and gives repair instructions;
it never silently launches legacy. To skip React prerequisites, explicitly run
`python run_web.py --ui legacy`. The toolkit and terminal also remain Node-free.

The Windows installer checks the fetched checkout's complete dependency requirements
and asks before installing/updating Node.js LTS. Declining completes base setup,
then offers a separate choice to launch legacy or exit. After installing Node,
open a new terminal if PATH still resolves an older version. Node.js is not a
Python `requirements.txt` dependency.

The server prints the exact address when it starts. A fresh configuration uses
`http://localhost:8357`; if you change `WEB_PORT` in `config.py`, use the port
shown by the launcher. React is served at `/play/`; `/` redirects there unless
the server was explicitly started with `--ui legacy`.

### AI Provider Setup

Open **Settings → AI Provider** and choose one of these modes:

- **OpenAI (GPT-5.x)** — *default*: The current, cost-optimized model matrix.
  Requires an OpenAI API key.
- **Legacy (GPT-4.1)**: The previous stable baseline, kept as a one-click toggle.
  Requires an OpenAI API key.
- **Gemini 3.1**: Uses Gemini models selected per call site. Requires a Google AI API key.
- **Local / Custom Server**: Connects to an OpenAI-compatible endpoint such as
  LM Studio, Ollama, vLLM, OpenRouter, or another remote server.

#### Why OpenAI (GPT-5.x) is now the default

The application no longer points every AI call at a single model. Each of the
~76 distinct AI call sites (main DM turns, combat refereeing, summaries,
validation, module generation, NPC coherence, and so on) is individually bound
to a specific model + reasoning setting that was chosen from blind quality/cost
evaluations. The default **OpenAI** provider routes the large majority of call
sites to the cheaper, faster `gpt-5.6-luna` (at the lowest reasoning tier that
still passed each site's tests), keeps `gpt-5.6-terra` where it measurably won,
and deliberately **retains the stronger `gpt-5.4` / `gpt-5.2`** on the two call
sites where the cheaper models regressed (combat refereeing and the initiative
tracker). The result is a large cost reduction versus the old GPT-5.2-everywhere
wiring, with no observed quality loss on the tested sites.

These bindings live in `model_registry.py` (`CALLSITE_BINDINGS`) and are the single
source of truth: every AI call is routed through `resolve_callsite_config(task_id,
provider)` at the shared call boundary, which sets the model + reasoning tier for that
call regardless of any older per-call-site constant. To confirm which model a call
actually used, read the response-derived record in
`debug/api_captures/api_calls_master.jsonl` (it logs `response.model`) — not a
pre-call routing snapshot.

**Prefer the old behavior?** Switch **Settings → AI Provider → Legacy (GPT-4.1)**
(or set `MODEL_PROVIDER = "legacy"` in `config.py`). The full GPT-4.1 /
GPT-4.1-mini path is unchanged and fully supported — nothing was removed, the
default just moved.

> ⚠️ **Feedback wanted on the new call-site bindings.** These model choices are
> new. If you notice a regression on the default OpenAI provider — worse
> narration, broken combat math, malformed JSON/updates, a stuck build, or any
> behavior that improves the moment you toggle back to **Legacy (GPT-4.1)** —
> please [open an issue](https://github.com/MoonlightByte/NeverEndingQuest/issues)
> and tell us **which action you took** and **roughly where in play** it
> happened (e.g. "combat, enemy turn" or "module generation, location step").
> That points us straight at the responsible call site so we can retune just
> that binding. In the meantime, Legacy is always a safe fallback.

For Local / Custom Server, the default endpoint is
`http://localhost:1234/v1`. The model name and API key are optional for local
servers; remote services may require both. Save the endpoint and select **Test
Connection** before starting a game.

> ⚙️ **Local models run with "thinking" / reasoning OFF.** Every Local/Custom
> call site sends `reasoning_effort: "none"`, so a model with a thinking mode
> (Gemma 4 in LM Studio, for example) answers directly. NeverEndingQuest's call
> sites are already highly structured (compression, validation, summaries,
> combat bookkeeping), so chain-of-thought adds little and costs a lot: with
> thinking on, Gemma 4 12B spent 15 minutes reasoning about a ten-line quest
> journal and returned nothing; with it off the same call returns in 5 seconds
> (issue #396). **Also disable thinking on the loaded model in LM Studio** (a
> per-model toggle or a model parameter, depending on the model) so a server
> that ignores the request flag behaves the same way. If a game call sits in
> "your local model server is working on it" for minutes, thinking is still on.
>
> The same preference **often applies to the OpenAI providers**: the default
> matrix already binds most call sites to the lowest reasoning tier that passed
> each site's tests. Higher reasoning is retained only where it measurably won.

#### Play locally: Firelight DM

[Firelight DM 12B](https://huggingface.co/LoupGarou/Firelight-DM-12B-GGUF) is the local dungeon master
model for the Firelight Engine: a fine-tune of Google's Gemma 4 12B that runs on your own graphics card
through LM Studio. It is an early release, tuned for character creation only, and it is not fault-free.
Nothing is claimed yet for running the adventure itself.

- **File:** `firelight-dm-12b-r1-Q6_K.gguf` (Q6_K, 9.8 GB), the only file published.
- **LM Studio settings:**
  - **Max Concurrent Predictions: 1.** The default is 4, and with 4 the model no longer fits on a 12 GB card.
  - Context Length: up to 73,728 on a 12 GB card.
  - GPU Offload: Max (all layers).
  - Thinking off: the game sends this itself on every local call.
  - Everything else: LM Studio defaults.
- **Connect the game:** load the model in LM Studio, then follow
  [Local / Custom Server Setup](#local--custom-server-setup): in **Settings > AI Provider** choose
  **Local / Custom Server**, keep `http://localhost:1234/v1`, select **Save**, then **Test Connection**.

The selected provider and non-secret endpoint settings persist in
`user_settings.json`. Keys entered through Settings use the operating system's
credential store when one is available. On a headless system without a usable
credential store, keys remain only in memory for the current process and must
be entered again after a restart. Existing keys in the local, gitignored
`config.py` remain supported.

> **Note**: The game is designed for the **web interface** which provides the optimal experience with real-time updates, character sheets, visual portraits, and the module toolkit.

## Key Features

### Core Game Systems
- **AI Dungeon Master** - Storytelling that adapts to your actions, by the model you choose (OpenAI, Gemini or local)
- **Firelight Engine** - SRD 5.2.1 mechanics decided by a compiled rules engine, not the language model (see [The Rules Engine](#the-rules-engine))
- **Turn-Based Combat** - Initiative tracking, with damage, saves, conditions and XP applied by the engine
- **Character Progression** - Full leveling system from 1-20 with all class features
- **Party Management** - Recruit NPCs, manage equipment, track relationships
- **Save/Load System** - Automatic progress saving with backup protection

Save also includes the recent on-screen conversation. Load restores the selected
save's display history instead of keeping dialogue from later play, and resuming
preserves it in both React and explicit legacy. Older saves without a captured
display transcript recover available saved narration with a notice; this is not
the complete original screen history. Reset clears the previous campaign display.

### Advanced Token Compression
- **70-90% Cost Reduction** - Revolutionary compression cuts API expenses dramatically
- **Open-Source Model Support** - Run with a local model such as Gemma 4 12B
- **Parallel Processing** - 5x faster compression with multi-threaded architecture
- **Smart Caching** - Intelligent compression cache reduces redundant processing
- **Compressed Prompts** - System prompts reduced from 101K to 8K characters (92% reduction)
- **Combat Optimization** - Special compression for verbose combat narration
- **Automatic Routing** - Intelligent model selection for optimal cost/quality balance

### Web Interface Features
- **Real-Time Updates** - Live game state synchronization via SocketIO
- **Character Sheets** - Interactive character information and inventory
- **Portrait System** - Visual character portraits with hover video previews
- **Combat Visualizer** - Turn-by-turn combat display with health tracking
- **Module Browser** - View and select available adventures
- **Settings Panel** - Customize game options and preferences
- **DM Voice (Text-to-Speech)** - Listen to DM narration with multiple voice engines:
  - Browser voices (free, offline) - Uses Web Speech API with system voices
  - OpenAI TTS (paid) - High-quality AI voices (Standard and HD models)
  - Voice preview, auto-play option, and response caching to reduce API costs

### Included Adventure Modules
- **The Thornwood Watch** (Level 1-2) - Defend a ranger outpost from bandits and corruption
- **Keep of Doom** (Level 3-5) - Explore a haunted keep and establish your stronghold
- **Shadows of Kharos** (Level 4-6) - Investigate a cursed lighthouse on a storm-wracked isle
- **Plus unlimited AI-generated adventures** based on your choices and interests

## Module Toolkit

**A content creation suite for building custom adventures.**

Access the toolkit from the web interface or launch directly with `python launch_toolkit.py`

### Module Generator & Builder
- **Visual Module Creation** - Web-based interface for creating complete adventures
- **AI-Assisted Generation** - Describe your vision, AI creates the content
- **Area & Location Builder** - Design interconnected regions with detailed locations
- **Plot Generator** - Create main quests, side quests, and narrative hooks
- **Module Stitching** - Seamlessly connect modules for epic campaigns
- **Validation System** - Ensures all content follows SRD 5.2.1 schemas

### NPC Generator
- **Instant NPC Creation** - Generate unique NPCs with full stats and backstories
- **Portrait Integration** - Automatic portrait assignment from graphic packs
- **Personality System** - Rich personalities, goals, and motivations
- **Relationship Tracking** - NPCs remember interactions across modules
- **Party Recruitment Ready** - Any NPC can potentially join the party

### Monster Generator
- **Custom Creature Creation** - Build unique monsters for your adventures
- **Bestiary Management** - Import/export creatures from the master compendium
- **CR Balancing** - Automatic challenge rating calculation
- **Ability Generation** - Create unique abilities and attacks
- **Visual Integration** - Assign portraits and animations from packs

### Module Media Generator
- **Batch Image Generation** - Create images for all NPCs and monsters in a module
- **Missing Asset Detection** - Automatically identifies characters without images
- **Style Consistency** - Apply consistent art styles across entire modules
- **Description Generation** - AI creates detailed visual descriptions for image generation
- **Progress Tracking** - Real-time status updates during batch generation
- **Selective Overwrite** - Choose whether to replace existing images

### Graphic Pack System
- **Reusable Asset Packs** - Share visual content across multiple modules
- **Pack Manager** - Create, import, export, and manage visual content packs
- **Module Independence** - Images stored in packs for easy module distribution
- **Style Templates** - Multiple visual styles (photorealistic, fantasy art, pixel art)
- **Thumbnail Generation** - Automatic thumbnail creation for galleries
- **Pack Merging** - Combine multiple packs into custom collections

### Style Management
- **Visual Themes** - Switch between different art styles
- **Custom Styles** - Create your own visual themes
- **Prompt Templates** - AI image generation prompts for consistency
- **Style Preview** - See how content looks in different styles

### Content Import/Export
- **Bestiary Integration** - Access the complete monster compendium
- **Module Sharing** - Export modules for community sharing
- **Pack Distribution** - Share graphic packs as ZIP files
- **Backup System** - Automatic backups of all custom content

## 📄 **Licensing**

NeverEndingQuest is licensed under the **Fair Source License 1.0** with comprehensive protection for its innovative systems:

### 🔒 **Fair Source License (5-year term)**
The entire codebase including AI prompts, conversation compression, and all game systems are protected.
- ✅ **Free for personal, educational, and non-commercial use**
- ✅ **Community contributions welcome**
- ✅ **Modify and customize freely for your campaigns**
- ❌ **Commercial competing use prohibited for 5 years**
- ⏰ **Becomes Apache 2.0 (fully open source) after 5 years**

### 📚 **SRD Content (CC-BY 4.0)**
Game mechanics use SRD 5.2.1 content from Wizards of the Coast.
- ✅ **SRD content used with proper attribution**
- ⚠️ **This is unofficial Fan Content**
- ℹ️ **Not affiliated with Wizards of the Coast**

See [LICENSING.md](LICENSING.md) for complete details, FAQ, and legal information.

## Installation

### Prerequisites
- Python 3.9 or higher
- Node.js LTS (required for the React player; legacy remains available without it)
- One AI provider: OpenAI, Gemini, or a local OpenAI-compatible server such as LM Studio
- 4GB+ RAM recommended
- Modern web browser (Chrome, Firefox, Edge)
- Windows or Linux, on an x86-64 processor (the rules engine in `bin/` is built for these two
  only; macOS and ARM computers are not supported)

### Setup Steps

1. **Clone the repository**
   ```bash
   git clone https://github.com/MoonlightByte/NeverEndingQuest.git
   cd NeverEndingQuest
   ```

2. **Install dependencies**
   ```bash
   python -m venv venv
   # Linux: source venv/bin/activate
   # Windows: venv\Scripts\activate
   pip install -r requirements.txt
   ```

   Install Node.js LTS from [nodejs.org](https://nodejs.org/) if you want the
   React player. The launcher handles `npm ci` and the production build.

3. **Create the local configuration**
   ```bash
   # Linux
   cp config_template.py config.py

   # Windows Command Prompt
   copy config_template.py config.py
   ```

   Provider selection and credentials can then be configured from **Settings →
   AI Provider**. Do not commit `config.py` or any API keys.

4. **Launch the game**
   ```bash
   # Default React player
   python run_web.py

   # React player (automatically builds frontend assets when needed)
   python run_web.py --ui react

   # Explicit legacy player (does not require Node.js)
   python run_web.py --ui legacy

   # Module Toolkit directly
   python launch_toolkit.py

   # Terminal interface (basic)
   python main.py
   ```

   Follow the URL printed by the launcher. With the unchanged template, explicit legacy
   opens at `http://localhost:8357/`, React at
   `http://localhost:8357/play/`, and the toolkit at
   `http://localhost:8357/toolkit`.

### First Time Setup
- Open Settings and select/test your AI provider before starting the game
- The AI wizard will guide you through character creation
- Choose from pre-built modules or generate a custom adventure
- Both web players use the same game state; React provides the component-based
  interface while legacy remains available through explicit boot selection

## The Rules Engine

### Why a separate engine
Language models tell good stories and keep poor ledgers. Left to do their own
bookkeeping they drift: a wand that never runs out, an arrow count that goes up, a
long rest that forgets a condition, a purse that pays twice. Validation prompts catch
some of this at a token cost, but they cannot make the arithmetic right by
construction.

NeverEndingQuest now separates the two jobs. The AI Dungeon Master narrates and
declares typed actions ("Eirik fires the wand at the blight", "the party rests until
morning"). A compiled rules engine, Firelight, applies the SRD 5.2.1 rules to those
declarations, refuses what the rules do not allow, and returns the resulting facts.
Code reconciles the engine's answer onto the character sheets. Nothing is matched by
keyword in the prose and nothing is guessed.

### How it works
- **Shipped binary**: the engine is a compiled command in `bin/` (`firelight-apply`
  for Linux, `firelight-apply.exe` for Windows; `nql-apply` is the same build under
  its old name until it is retired). `bin/FIRELIGHT_ENGINE_VERSION.txt` records the
  engine release the shipped pair was built from, and the code on `main` never runs
  ahead of its engine. The engine's source is public in its own repository,
  [Firelight](https://github.com/MoonlightByte/firelight).
- **One call, one process**: each request is one JSON document each way. The engine
  holds no state between calls; the game keeps the returned checkpoint and hands it
  back on the next call.
- **The world is built at startup** from the party's character sheets, storage
  containers, the installed modules' places and people, and the SRD rules and item
  pack in `data/srd/`.
- **Journal and replay**: every change the engine makes is journaled with the
  request that caused it. A save can be replayed from the journal without the engine,
  and a retried request is applied once.
- **Refusals correct the storyteller**: when the engine refuses a declaration (not
  enough charges, an item the character does not hold, a condition that forbids the
  action) the Dungeon Master is told why and redeclares. For a player's own action
  the game narrates the failure and asks what they do instead; it never chooses for
  them.
- **If the binary cannot run**, engine-backed actions are either refused with a
  message or kept on the previous arithmetic path, depending on the surface. Saves
  are never corrupted either way.

### What the engine decides today
| Area | Decided by the engine |
|---|---|
| Money and trade | Coin balances, buying from the SRD item pack, giving and splitting between characters, inventory consolidation |
| Storage | Location containers: store, retrieve, shared party access |
| Equipment | Quantity changes, equipped state, armor class from what is worn, the link from a row to its SRD pack definition |
| Character totals | Ability modifiers, proficiency, saves, skills, expertise; checks and saving throws with advantage, disadvantage and condition roll modes |
| Resources | Hit points, temporary hit points, spell slots, class feature uses, long rests, ammunition (shots, pickups, after-fight recovery) |
| Conditions and effects | Timed effects on the engine's clock, SRD conditions and exhaustion, concentration and its saves |
| Combat | Damage and healing, saves, conditions, concentration, monster save abilities and recharge riders, XP awards |
| Charged items | Charge counts, recharge from the item's rule at its boundary, engine-minted dice seeds, use in and out of combat, exhausted outcomes (a wand that crumbles or holds on its last charge) |
| Progression | Experience totals, level-up growth tables |
| Quests | Quest status as an engine record, including quests the party bypassed |
| World and places | Who and what is at every location (the live roster), module declarations and NPC dispositions, drop-in module typing, the party's position after travel |

### What is still being moved
- **Travel led by the engine's map** inside a module: built and in live acceptance.
  Travel time and cross-module travel follow it.
- **Module build time**: routes and travel ticks from the generator, and the engine
  consulted during generation.
- **Module publication edge cases**, such as a dropped-in module refused for a stale
  party tracker (issue #586).
- **Not yet engine-backed**: charged items held by monsters and NPC shop stock.
- **Not being migrated**: fights started under the pre-agentic combat pipeline, and
  saves from before the engine, stay on the old path.

Each step lands as one small change with an offline gate against the real engine and a
live headless playthrough before it merges. The merge history on `main` records the
sequence (branches named `feat/nql-*`, `feat/e12*`, `feat/c*`, `feat/charges-host-*`,
`feat/m*`, `feat/n*`).


## How It Overcomes AI Limitations

### The Context Window Challenge
Traditional AI systems have limited memory - typically 100-200k tokens. In a text-heavy RPG, this means:
- Conversations get truncated after a few hours of play
- NPCs "forget" your previous interactions
- Story continuity breaks between sessions
- Module transitions lose important context

### The Bookkeeping Challenge
A second limit is arithmetic. A model narrating a fight will miscount arrows, forget a
spent charge, or heal past the maximum, and no amount of context fixes that. The answer
is a separate rules engine that decides the mechanics; see
[The Rules Engine](#the-rules-engine).


### Our Solution: Intelligent Conversation Compression

NeverEndingQuest implements a sophisticated compression pipeline that maintains full contextual understanding:

#### 1. **Living Summary Generation & Chronicle System**
- Each module generates a comprehensive living summary upon exit that captures the complete adventure
- AI analyzes the entire module conversation and creates beautifully written fantasy prose summaries
- Living summaries are completely regenerated (not appended) on each visit to incorporate new experiences
- Original events preserved in elevated narrative form while reducing tokens by 85-90%
- **Chronicle Format**: Compressed histories are clearly labeled as "CHRONICLE" - these are historical records of actual gameplay, not metadata
- **Visit Evolution**: Summaries become richer and more detailed with each return visit
- **Single File System**: Always `[Module_Name]_summary_001.json` - never increments, always regenerates

#### 2. **Hub-and-Spoke Architecture with Module-Specific Conversations**
```
Module Structure:
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│ Thornwood   │────►│   Keep of   │────►│ Silver Vein │
│   Watch     │◄────│    Doom     │◄────│  Whispers   │
└─────────────┘     └─────────────┘     └─────────────┘
       │                    │                    │
       └────────────────────┴────────────────────┘
                    Shared Context
                 (Character History)

Module Conversation Management:
┌─────────────────┐     ┌─────────────────┐
│ Current Module  │────►│ Module Archive  │
│ Conversation    │     │ (Auto-saved)    │
└─────────────────┘     └─────────────────┘
         ↓                       ↓
┌─────────────────┐     ┌─────────────────┐
│ New Module      │◄────│ Previous Conv.  │
│ (Fresh Start)   │     │ (Auto-restored) │
└─────────────────┘     └─────────────────┘
```

- Each module is a self-contained geographic region with its own conversation history
- **Module-Specific Conversations**: When leaving a module, conversations are archived and cleared
- **Automatic Restoration**: Returning to a module restores its specific conversation history
- **Prevents Infinite Buildup**: Each module maintains its own context bubble, preventing token explosion
- Return to any location with full memory of past events specific to that module

#### 3. **Living World Persistence with Smart Summary Management**
- **NPC Memory**: Characters remember your entire relationship history through living summaries
- **Dynamic NPC Context**: Real-time NPC discovery system provides complete context for AI interactions
- **Validation-Aware NPCs**: Automatic NPC tracking prevents hallucination and ensures consistency
- **Incremental Conversation Compression**: Intelligent compression preserves recent context while reducing token usage
- **Decision Consequences**: Past choices affect future module availability
- **World State Tracking**: Completed quests permanently change the world
- **Cross-Module Continuity**: Items, relationships, and reputation carry forward
- **Living Summary System**: Each module maintains a single, evolving summary that updates with each visit
- **Visit Tracking**: System tracks `visitCount`, `firstVisitDate`, and `lastVisitDate` for each module
- **Smart Context Injection**: Previous module summaries are injected as campaign context, excluding the current module to prevent duplication

### Benefits
- **Truly Infinite Campaigns**: Play for hundreds of hours without context loss across multiple adventures
- **Persistent Relationships**: NPCs remember you after months of real-time play through living summaries
- **Coherent Storytelling**: Every adventure builds on previous experiences with complete cross-module continuity
- **Zero Context Contamination**: Each module maintains its own conversation bubble, preventing token explosion
- **Seamless Module Returns**: Full conversation history restored when revisiting any module
- **Living World Evolution**: Summaries grow richer with each visit, tracking your expanding impact
- **Optimized Performance**: Module separation prevents infinite context growth while preserving complete history
- **Smart Context Management**: Campaign summaries provide relevant background without duplication
- **Visit Progression Tracking**: Rich metadata shows your journey across the world over time
- **Reduced API Costs**: 60-70% cost reduction through compression and intelligent model routing

## Advanced Token Compression System

### 🌟 CORE FEATURE - Now Production Ready!
The Advanced Token Compression System has graduated from experimental to **CORE FEATURE** status in v0.3.0. This revolutionary technology is now the foundation of NeverEndingQuest's AI architecture, enabling unprecedented cost savings and local model compatibility while maintaining complete game fidelity.

### Key Benefits
- **Cost Reduction**: 60-70% reduction in OpenAI API costs through compression and intelligent routing
- **Open-Source Compatibility**: Reduced context from 100K+ to under 10K tokens enables local model deployment
- **Performance**: Faster inference times with smaller contexts
- **Scalability**: Support for longer play sessions without context overflow
- **Local Deployment**: Run the game on consumer GPUs with a local model such as Gemma 4 12B

### Compression Technologies

#### 1. Parallel Conversation Compression (`utils/compression/conversation_compressor_parallel.py`)
The system uses advanced parallel processing to compress conversation history in real-time:

- **Parallel Processing**: ThreadPoolExecutor with up to 5 workers for concurrent compression
- **Smart Caching**: MD5 hash-based caching prevents re-compression of identical messages
- **Selective Compression**: Preserves last 2 user messages for immediate context while compressing older history
- **Token Reduction**: Achieves 76-82% reduction per message while maintaining narrative continuity
- **Configuration**: Toggle system-wide with `COMPRESSION_ENABLED` flag in `model_config.py`

**Performance Metrics:**
- Average compression ratio: 76-82% per message
- Processing speed: 5 messages compressed simultaneously
- Cache hit rate: ~40% in typical gameplay

#### 2. Compressed System Prompts
Revolutionary @TAG machine language format reduces prompt sizes by 87-92%:

**`system_prompt_compressed.txt`**: Main game prompt
- Original: 101,000 characters
- Compressed: 8,000 characters
- Reduction: 92%

**`validation_prompt_compressed.txt`**: Validation prompt
- Original: 48,000 characters
- Compressed: 6,500 characters
- Reduction: 87%

**Compression Methodology:**
```
@FMT: Formatting rules and output constraints
@ACTIONS: Available game actions with exact parameter contracts
@PARAMS: Precise parameter specifications
@OUTPUT_CONSTRAINTS: ASCII-only enforcement (Windows compatibility)
@EXAMPLES: Action usage examples
```

This structured notation maintains all game rules while dramatically reducing token usage.

#### 3. Module Transition Compression
Intelligent conversation archiving during module transitions:

- **Automatic Archiving**: Conversations compressed when transitioning between adventure modules
- **AI-Generated Summaries**: Beautiful prose summaries preserve adventure context
- **Chronological Timeline**: Complete adventure history maintained across all modules
- **Smart Segmentation**: Two-condition boundary detection for optimal compression points
- **Implementation**: `check_and_process_module_transitions()` in `main.py`

#### 4. Combat Message Compression
Special handling for verbose combat narration:

- **Combat Narration**: Reduces messages from 4,630 to ~850 characters (82% reduction)
- **Dice Preservation**: Maintains all dice rolls and damage calculations for validation
- **State Tracking**: Preserves `preroll_cache` and combat state for rule compliance
- **Fidelity**: Full combat mechanics preserved despite compression

Example:
```
Original: "The orc chieftain raises his massive battle-axe high above his head, muscles rippling with primal fury as he brings it down in a devastating arc toward your shoulder. The blade bites deep into your armor... [4,630 chars]"

Compressed: "Orc chieftain attacks with battle-axe. Hit: 18 vs AC 16. Damage: 2d8+5=13 slashing. You: 45->32 HP. Status: wounded, bleeding (1d4/turn)... [850 chars]"
```

#### 5. Action Prediction & Per-Call-Site Model Routing (`utils/action_predictor.py`)

NeverEndingQuest no longer uses one model setting for every AI request. The
selected provider supplies a tested model configuration for each call site,
including narration, action prediction, structured character updates, combat,
summaries, validation, module creation, and transitions.

- **Legacy** preserves the GPT-4.1 behavior used as the stable baseline.
- **OpenAI** and **Gemini** use task-specific models and reasoning settings.
- **Local / Custom Server** sends the same gameplay contracts through an
  OpenAI-compatible endpoint using the configured local model.
- Provider changes apply at runtime and persist for the next launch.

Action prediction still decides whether a turn requires structured game-state
operations, but users do not need to assign models manually. The authoritative
per-call-site configuration lives in `model_config.py`.

### Configuration & Setup

#### Compression Configuration

Compression is enabled by default. Advanced developers can inspect its master
switch and the provider/call-site model matrix in `model_config.py`. The older
single-model and mini-model settings shown in previous README versions are no
longer the source of truth.

#### Monitoring & Telemetry
The system includes comprehensive telemetry for optimization:

- **Usage Tracking**: `openai_usage_tracker.py` logs all API calls
- **Token Analytics**: Per-endpoint token consumption statistics
- **Spike Detection**: Automatic detection of usage anomalies
- **Migration Planning**: Data for transitioning to local models
- **Log Location**: `telemetry_log.jsonl` for analysis

### Open-Source Model Compatibility

The compression system enables deployment with open-source models:

#### Compatible Models
- **Gemma 4 12B** (`google/gemma-4-12b-qat`): the smallest verified local model
- **Firelight DM 12B**: a Gemma 4 12B fine-tune for the engine, an early release tuned for character
  creation; see [Play locally: Firelight DM](#play-locally-firelight-dm)
- Other models are not recommended at this time; see the Local / Custom Server
  section for what was verified and what is known not to work
- **Solar**: 10K context window

#### Local Deployment Benefits
- **GPU Requirements**: Reduced from 48GB to 8-16GB VRAM
- **Inference Speed**: 3-5x faster with compressed contexts
- **Memory Usage**: 80% reduction in RAM requirements
- **Batch Processing**: Support for multiple concurrent games

#### Local / Custom Server Setup

NeverEndingQuest can connect to LM Studio and other OpenAI-compatible servers
without a special launcher:

1. Start the server and load a model.
2. Launch either web player.
3. Open **Settings → AI Provider** and choose **Local / Custom Server**.
4. Enter the base URL, normally `http://localhost:1234/v1` for LM Studio or
   `http://localhost:11434/v1` for Ollama (pull the model first with
   `ollama pull <model>` and enter that name as the model identifier).
5. Optionally enter a model identifier and API key. Local servers commonly need
   neither; hosted compatible services commonly require both.
6. Select **Save**, then **Test Connection**.

Connection success proves endpoint compatibility, not full gameplay quality.
Local models must follow long prompts, compressed tags, and structured game
contracts reliably; combat and game-state updates are the most demanding paths.
The Legacy GPT-4.1 provider remains the recommended quality baseline.

**Local model compatibility (verified 2026-09-13, LM Studio 0.4.24):**

- **Smallest recommended local model: `google/gemma-4-12b-qat` (Gemma 4 12B).**
  It completes character creation and plays the main loop with correct rules
  (Standard Array, racial bonuses, armor class) and one review round per answer.
  Run it with thinking off: the game asks for `reasoning_effort: "none"` on
  every local call, and the model's own thinking toggle in LM Studio should be
  off as well (see the note under Choosing a provider).
- **Not supported: `qwen/qwen3.5-9b`.** It cannot follow the game's prompt and
  schema contracts: it fabricates rules (a made-up "Standard Array with Human
  bonuses"), rejects correct player answers, and loops in the character-creation
  review without ever finalizing a character. The connection test passes; the
  game does not. Models that fail this way are a prompt/schema-adherence
  problem, not a connection problem, and no server setting fixes them.
- Other local models are not recommended at this time. Smaller or weaker
  instruction-following models than Gemma 4 12B should be expected to fail the
  same way.

#### 🧪 LM Studio Compatibility Notes

NeverEndingQuest supports LM Studio through its OpenAI-compatible API. Local
model behavior varies substantially by model, quantization, context size, and
hardware.

**⚠️ Important limitations:**

- Local models may produce malformed structured actions or inconsistent rules interpretations.
- Character updates, combat, module transitions, and parallel requests require strong instruction following.
- Context and memory requirements grow during long campaigns; they cannot be inferred from a successful connection test.
- Performance and required RAM/VRAM depend on the chosen model, quantization, context, and server configuration.

Use the largest practical context window for your model and hardware. A small
context can be enough to test the connection while still being insufficient for
long sessions or complete prompt contracts. If you experience malformed JSON or
poor prompt adherence, try a stronger instruction-following model, a larger
context, or a lower server-side temperature.

**Possible local-model issues**:
- JSON parsing errors during complex combat or state updates
- Inconsistent action detection compared with the Legacy GPT-4.1 baseline
- May require manual intervention for edge cases
- Slower response times on CPU-only systems
- Parallel requests may cause response delays or errors

The older direct/proxy batch files and logging tools remain available for
advanced diagnosis, but they are no longer the primary setup path. For normal
play, configure and test the endpoint from Settings.

### Performance Metrics Summary

| Component | Original Size | Compressed Size | Reduction |
|-----------|--------------|-----------------|-----------|
| System Prompt | 101K chars | 8K chars | 92% |
| Validation Prompt | 48K chars | 6.5K chars | 87% |
| Combat Messages | 4.6K chars | 850 chars | 82% |
| Conversation History | 100K+ tokens | <10K tokens | 90%+ |
| Overall API Costs | Baseline | 30-40% of original | 60-70% |

### Advanced Features

#### Compression Cache System
- **MD5 Hashing**: Identifies duplicate messages instantly
- **LRU Cache**: Most recent 1000 compressions cached
- **Hit Rate**: ~40% cache hits in typical gameplay
- **Memory Usage**: <50MB for full cache

#### Adaptive Compression Levels
The system automatically adjusts compression based on content type:
- **Narrative**: Maximum compression (80-85%)
- **Combat**: Balanced compression (75-80%) preserving mechanics
- **Technical**: Minimal compression (60-70%) for rule clarity
- **Character Sheets**: No compression (data integrity)

#### Future Enhancements
- **Model-Specific Optimization**: Tailored compression for each LLM
- **Dynamic Context Windows**: Automatic adjustment based on model
- **Streaming Compression**: Real-time compression during generation
- **Multi-Language Support**: Compression for non-English gameplay

## Game Features

### SRD 5.2.1 Rules Implementation
- **Complete Character System** - All classes, races, backgrounds from SRD
- **Spell System** - Full spellcasting with components and concentration; slots and concentration tracked by the engine
- **Combat Mechanics** - Actions, bonus actions, reactions, opportunity attacks; damage, saves and XP applied by the engine
- **Conditions & Effects** - Standard conditions, exhaustion and timed effects kept on the engine's clock
- **Equipment & Magic Items** - Inventory and attunement, plus the SRD item pack with charged items that recharge and run out
- **Skill Checks & Saves** - Totals, advantage/disadvantage and condition roll modes from the engine

### AI-Powered Features
- **Adaptive Storytelling** - AI responds to creative solutions and unexpected actions
- **Dynamic NPCs** - Characters with personalities that evolve based on interactions
- **Tactical Combat AI** - Intelligent enemy behavior and positioning
- **Content Generation** - Endless adventures created based on your interests
- **Natural Language** - Use plain English, no commands to memorize
- **Open-Ended Play** - NPCs can be convinced, negotiated with, or surprised; the engine still applies the rules

### Module System
- **Self-Contained Adventures** - Each module is a complete experience
- **Seamless Transitions** - Travel between modules with full continuity
- **Level Progression** - Modules scale from levels 1-20
- **Geographic Regions** - Modules represent interconnected world areas
- **Plot Integration** - Main quests span multiple modules
- **Living World** - Completed modules permanently change the world state

### Party & NPC Systems
- **Party Recruitment** - Convince any NPC to join your adventures
- **Relationship Tracking** - NPCs remember all interactions and develop bonds
- **Party Combat** - NPCs fight alongside you with unique abilities
- **Character Arcs** - Party members have personal quests and growth
- **Cross-Module Memory** - Companions remember adventures across regions

### Inventory & Storage
- **Natural Language Commands** - "I store my gold in a chest here"
- **Location-Based Storage** - Create storage anywhere in the world
- **Container Types** - Chests, barrels, lockboxes with different capacities
- **Party Access** - Shared storage accessible by all party members
- **Persistent Storage** - Items remain safe across sessions and modules

### Player Housing & Hubs
- **Claim Any Location** - Transform locations into permanent bases
- **Hub Services** - Rest, storage, training, research facilities
- **Multiple Bases** - Maintain strongholds across different regions
- **Ownership Types** - Personal, party, or faction-controlled
- **Base Upgrades** - Improve facilities as you progress

## Technical Architecture

### Manager Pattern Implementation
The codebase follows a clean Manager Pattern for all major subsystems:

- **CampaignManager** - Orchestrates module transitions and world state
- **CombatManager** - Handles turn-based combat with validation
- **StorageManager** - Manages player inventory and storage systems
- **LocationManager** - Controls location features and transitions
- **LevelUpManager** - Processes character progression in isolation
- **StatusManager** - Provides real-time feedback across interfaces
- **ModulePathManager** - Abstracts file system for module data
- **IncrementalLocationCompressor** - Automatically compresses conversation history at current location
- **CompanionMemoryManager** - Tracks NPC relationships and interactions

### Rules Engine Integration
- **`bin/firelight-apply`** - The compiled Firelight engine; `core/nql/apply.py` runs it as a subprocess, one JSON document each way, with a timeout
- **`core/nql/`** - One host module per rules domain: genesis, storage, currency, transfer, equipment, armor_class, checks, effects, resources, ammunition, concentration, experience, leveling, occupants, travel, acquisition, item_catalog, stats
- **Typed declarations** - The Dungeon Master's structured actions are the only input; prose is never parsed for rules
- **Checkpoint and journal** - The host keeps the engine's checkpoint and journals every applied change with its request id; replay is deterministic and a retried request applies once
- **Version pinning** - `bin/FIRELIGHT_ENGINE_VERSION.txt` names the engine release; code and binary move together


### Module-Centric Architecture
```
modules/[module_name]/
├── areas/              # Location files (area_id.json)
├── characters/         # NPCs and party members
├── monsters/           # Module-specific creatures
├── encounters/         # Combat encounters
├── images/            # Screenshots and portraits
├── module_plot.json   # Quest progression
├── module_items.json  # Typed loot items (optional)
├── party_tracker.json # Party state
├── module_context.json     # Index of areas, NPCs and references
└── module_declaration.json # Start, gateways and routes
```

### Atomic Operations
All state modifications use atomic patterns:
1. Create backup of affected files
2. Perform operation with validation
3. Verify final state integrity
4. Clean up on success OR restore on failure

### Web Interface Architecture
- **Flask Backend** - RESTful API for game operations
- **SocketIO** - Real-time bidirectional communication
- **Queue-Based Output** - Thread-safe console streaming
- **Session Management** - Synchronized state across interfaces
- **Static File Serving** - Efficient portrait and video delivery

### AI Integration Patterns
- **Specialized Models** - A model and reasoning setting chosen per call site
- **Validation Layers** - AI responses validated before application
- **Fallback Mechanisms** - Graceful degradation on AI failures
- **Subprocess Isolation** - Complex operations in separate processes
- **Token Management** - Intelligent context window optimization

### Portrait System Integration
The game features a sophisticated portrait system with video previews:

- **Dynamic Portraits** - Characters display appropriate emotional states
- **Video Previews** - Hover over portraits to see animated previews
- **Pack Integration** - Portraits sourced from active graphic packs
- **Fallback System** - Graceful degradation if media unavailable
- **Unified Popups** - Consistent behavior across all character types

## Advanced Features

### How the Campaign World Works

#### Location-Based Module System
The game uses a revolutionary **geographic boundary system** instead of traditional campaign chapters:

- **Modules as Geographic Regions**: Each adventure module represents a geographic area network (village + forest + dungeon)
- **Organic World Growth**: The world map expands naturally as you add new modules - no predetermined geography needed
- **Automatic Transitions**: When you travel to a new area, the system automatically detects if you're entering a different module
- **Living World Memory**: Every location remembers your visits and the world evolves based on accumulated decisions

#### How Modules Connect
```
Example World Evolution:
Keep_of_Doom: Harrow's Hollow (village) → Gloamwood (forest) → Shadowfall Keep (ruins)
+ Crystal_Peaks: Frostspire Village (mountain town) → Ice Caverns (frozen depths)
= AI Connection: "Mountain paths from Harrow's Hollow lead to Frostspire Village"
```

The AI analyzes area descriptions and themes to suggest natural narrative bridges between modules.

#### Adventure Continuity
- **Chronicle System**: When you leave a module, the system generates a beautiful prose summary of your adventure
- **Context Accumulation**: Return visits include full history of previous adventures in that region
- **Character Relationships**: NPCs remember you across modules and adventures continue to evolve
- **Consequence Tracking**: Major decisions affect future adventures and available story paths

### 🌍 Community Module Compatibility

**Maximum compatibility with community content!** The system is designed for seamless integration:

- **Universal Module Support**: Any properly formatted module works automatically - no configuration needed
- **Intelligent Conflict Resolution**: Automatically resolves duplicate area IDs, location conflicts, and naming collisions
- **Safety Validation**: Multi-layer content review ensures family-friendly and schema-compliant modules
- **AI Auto-Integration**: Analyzes module themes and generates natural narrative connections to your world
- **Level-Based Discovery**: New modules appear in progression based on your character's advancement
- **Plug-and-Play**: Simply drop modules in the `modules/` directory and they integrate on next startup

### Module Creation & Sharing
- **Web Module Builder**: Interactive web interface for creating complete adventure modules
- **AI-Assisted Creation**: AI helps generate cohesive module content that integrates seamlessly
- **Real-time Progress Tracking**: Visual progress bar shows module generation stages
- **Community Standards**: Built-in validation ensures your modules work perfectly for other players
- **Organic Integration**: New modules connect naturally to existing worlds without manual configuration

### Key System Features

#### Context Management System
- **Conversation Compression Pipeline** - 85-90% token reduction
- **Chronicle Generation** - Beautiful AI-generated adventure summaries
- **Hub-and-Spoke Architecture** - Isolated modules with shared context
- **Living World Memory** - Complete relationship and consequence tracking
- **Automatic Compression** - Seamless token limit management

#### Module Generation & Management
- **Web Module Builder** - Interactive creation interface
- **Context-Aware Generation** - Consistent content across modules
- **Schema Compliance** - Strict SRD 5.2.1 validation
- **Community Support** - Share and integrate player modules
- **Safety Validation** - Automatic content review
- **AI Auto-Creation** - Dynamic module generation based on play
- **Narrative Parsing** - Natural language module descriptions

#### Player Housing & Hub System
- **Establish Hubs**: Transform any location into a permanent base of operations
- **Hub Services**: Rest, storage, gathering, training, research facilities automatically available
- **Ownership Types**: Party-owned, shared arrangements, or individual strongholds
- **Hub Persistence**: Return from any adventure to your established bases
- **Multi-Hub Support**: Maintain multiple bases across different regions and modules

**Hub Types Available:**
- **Strongholds**: Fortified keeps and castles for defensive operations
- **Settlements**: Villages and towns for commerce and community building
- **Taverns**: Social hubs for information gathering and party meetings
- **Specialized Facilities**: Wizard towers, temples, guildhalls with unique services

#### Player Storage System
- **Natural Language Storage**: Use intuitive commands like "I store my gold in a chest here"
- **Location-Based Containers**: Create storage at any location using available containers
- **Persistent Storage**: Items remain safely stored across sessions and module transitions
- **Party Accessibility**: All party members can access shared storage by default
- **Automatic Inventory Management**: System handles all inventory transfers with full safety protocols

**Storage Features:**
- **Container Types**: Chests, lockboxes, barrels, crates, strongboxes
- **Smart Organization**: AI helps organize items by type and importance
- **Secure Storage**: Containers tied to specific locations for security
- **Visual Integration**: Storage automatically appears in location descriptions

#### NPC Party Recruitment System

**Build your party by recruiting NPCs you meet during your adventures!**

- **Ask Anyone**: Approach any NPC and ask them to join your party
- **AI Evaluation**: The AI considers the NPC's personality, goals, current situation, and relationship with you
- **Natural Roleplay**: Use persuasion, offer payment, complete quests, or appeal to their motivations
- **Persistent Companions**: Recruited NPCs travel with you across modules and remember shared experiences
- **Dynamic Relationships**: Party NPCs develop bonds with each other and react to your decisions
- **Full Character Sheets**: NPCs become full party members with stats, equipment, and progression

**Recruitment Examples:**
- *"Who can you spare to help us?"* → Scout volunteers and AI evaluates if they can leave their duties
- *"Mira, would you like to join us? We could use a skilled healer on our journey."* → AI considers her personality and current situation
- *"Gareth, we're heading to dangerous lands. Your sword arm would be welcome."* → AI weighs his courage against his responsibilities
- *"Can anyone help with this mission?"* → Multiple NPCs may volunteer, but only appropriate ones will actually join

**NPC Party Features:**
- **Smart Recruitment**: NPCs evaluate your requests based on their personality, duties, and relationship with you
- **Realistic Responses**: Some NPCs may decline if they can't leave their post or don't trust you yet
- **Natural Conversation**: Ask for help, and NPCs will respond in character - no special commands needed
- **Combat Participation**: NPCs fight alongside you with full AI tactical decisions
- **Skill Contributions**: NPCs use their unique abilities to solve problems and overcome challenges
- **Story Integration**: Party NPCs contribute to roleplay and have their own character arcs
- **Cross-Module Continuity**: Your companions remember adventures across different modules
- **Character Development**: NPCs grow and change based on shared experiences

#### AI-Driven Module Auto-Generation
- **Contextual Adventures**: AI analyzes party history to create personalized modules
- **Seamless Integration**: New modules connect naturally to existing world geography
- **Dynamic Scaling**: Adventures adjust to party level and accumulated experience
- **Narrative Continuity**: References previous adventures and established relationships

**Auto-Generation Triggers:**
- **Adventure Completion**: New modules generated when current adventures conclude
- **Player Interest**: AI detects story hooks and creates relevant content
- **World Events**: Major decisions trigger consequences in new regions
- **Party Progression**: Level advancement unlocks higher-tier adventure options

#### Living Campaign World Integration
- **Isolated Module Architecture**: Each module operates independently while maintaining world coherence
- **AI Travel Narration**: Seamless transitions between modules with atmospheric descriptions
- **World Registry**: Central tracking of all modules, areas, and their relationships
- **Cross-Module Consequences**: Actions in one module affect opportunities in others

## Usage Examples

### Starting Your Adventure
```bash
# Open the default React player
python run_web.py

# Or launch one directly
python run_web.py --ui react
python run_web.py --ui legacy

# Follow the URL printed in the terminal (normally localhost:8357)
# Follow the AI wizard for character creation
```

### Using the Module Toolkit
```bash
# Open toolkit directly
python launch_toolkit.py
# Or open /toolkit on the server URL printed by the launcher

# Create a new module:
1. Click "Create Module"
2. Enter module details and description
3. AI generates complete adventure
4. Review and customize as needed
```

### Managing Graphic Packs and Module Media
```python
# From the toolkit interface:

# Graphic Pack Management:
1. Go to "Graphic Pack Management" tab
2. Create new pack or select existing
3. Set as active pack for image storage
4. Export pack as ZIP for sharing

# Module Media Generation:
1. Go to "Module Media Generator" tab
2. Select module and art style
3. Review NPCs/monsters without images
4. Click "Generate Selected" for batch creation
5. Images automatically saved to active pack
```

### Natural Language Storage
```
Player: "I want to store my extra weapons in a chest here"
AI: *Creates storage container and transfers items*

Player: "What do we have stored at the keep?"
AI: *Lists all containers and contents at that location*
```

### NPC Recruitment
```
Player: "Elena, would you join us on our quest?"
AI: *Elena considers your relationship and her goals*
AI: "After what you've done for this town, I'd be honored to join you."
*Elena added to party with full stats*
```

### Combat Example
```
AI: "Roll for initiative!"
Player: "I cast fireball at the grouped enemies"
AI: *Calculates damage, saves, and effects*
AI: "The explosion engulfs three goblins..."
```

## Project Structure

### Directory Organization
```
/
├── core/                    # Core game engine modules
│   ├── ai/                 # AI integration (action_handler, dm_wrapper, etc.)
│   ├── generators/         # Content generation (module_builder, npc_builder, etc.)
│   ├── managers/           # System management (combat_manager, storage_manager, etc.)
│   ├── validation/         # Data validation systems
│   └── toolkit/           # Module toolkit components
├── utils/                  # Utility functions and helpers
│   └── compression/        # Token compression scripts
├── updates/               # State update modules
├── web/                   # Web interface
├── debug/                 # Debugging and development tools
│   ├── api_captures/      # API request/response captures
│   └── logs/              # Debug and error logs
├── modules/               # Adventure modules and game data
│   ├── conversation_history/  # All conversation files
│   ├── campaign_archives/     # Archived module conversations
│   ├── campaign_summaries/    # Living AI-generated summaries
│   └── [module_name]/        # Individual adventure modules
├── graphic_packs/         # Visual content packs
├── prompts/               # AI system prompts
├── schemas/               # JSON validation schemas
└── data/                  # Game data files
```

### Core Systems
- **Entry Points**
  - `main.py` - Terminal interface game loop
  - `run_web.py` - Web interface launcher
  - `launch_toolkit.py` - Module toolkit launcher
  - `web/web_interface.py` - Flask server and routes

- **Core Modules** (`core/`)
  - `ai/` - AI integration and DM logic
  - `generators/` - Content generation systems
  - `managers/` - System orchestration
  - `validation/` - Data validation
  - `toolkit/` - Module toolkit components

- **Support Systems** (`utils/`)
  - File operations and encoding
  - Logging and debugging
  - Character progression
  - Module path management

### Module Toolkit Components
- `core/toolkit/monster_generator.py` - Creature creation
- `core/toolkit/npc_generator.py` - NPC generation
- `core/toolkit/pack_manager.py` - Graphic pack management
- `core/toolkit/style_manager.py` - Visual style templates
- `core/toolkit/video_processor.py` - Portrait video processing
- `core/toolkit/pack_integration.py` - Pack activation system

### Data Organization
- `modules/` - Adventure modules and game data
- `graphic_packs/` - Visual content packs
- `data/bestiary/` - Monster compendium
- `data/styles/` - Style templates
- `schemas/` - JSON validation schemas
- `prompts/` - AI system prompts
- `templates/` - Web interface templates

## Configuration

### AI Provider and Credentials

Use **Settings → AI Provider** in the web interface instead of assigning a
single model in `config.py`. Choose OpenAI (default), Legacy, Gemini, or Local /
Custom Server. The application maintains its tested per-call-site model matrix in
`model_config.py`, and the active provider persists in `user_settings.json`.

- **Default provider is `openai`** (the cost-optimized GPT-5.x call-site matrix).
  Set `MODEL_PROVIDER = "legacy"` in `config.py`, or use the Settings panel, to
  run the GPT-4.1 baseline instead.
- Legacy and OpenAI require an OpenAI API key.
- Gemini requires a Google AI API key.
- Local endpoints generally do not require a key; hosted compatible endpoints may.
- Use **Test Connection** after configuring a Local / Custom Server.
- Never commit `config.py`, `user_settings.json`, API keys, or captured provider traffic.

### Web Interface Settings
- **Port**: 8357 by default (set `WEB_PORT` in local `config.py` to change it)
- **Host**: Loopback-only by default. Advanced operators can set `NEQ_WEB_HOST`;
  exposing the server beyond the local computer also requires a long random
  `NEQ_OPERATOR_TOKEN`.
- **Debug Mode**: Disabled by default for production

### System Requirements
- **Python**: 3.9 or higher
- **RAM**: 4GB minimum, 8GB recommended
- **Storage**: 2GB for base install, more for packs
- **Network**: Internet connection for cloud providers; not required for a fully local endpoint
- **Browser**: Chrome, Firefox, or Edge (latest versions)

## Community Module Safety

The module stitcher includes comprehensive safety protocols for community-created content:

### Automatic Safety Validation
- **Content Review**: AI analyzes all module content for family-friendly appropriateness
- **File Security**: Blocks executable files, oversized content, and malicious patterns
- **Schema Compliance**: Validates JSON structure against 5th edition schemas
- **ID Conflict Resolution**: Automatically resolves duplicate area/location identifiers

### How It Works
```
New module detected → Security scan → Content safety check → Schema validation → Conflict resolution → Integration
```

### For Module Creators
- Use unique area IDs to avoid conflicts
- Keep files under 10MB (JSON/text only)
- Create family-friendly content
- Follow SRD 5.2.1 schemas
- Test with validation tools
- Include module documentation

### For Players
- Download modules from trusted sources
- System provides multiple safety layers automatically
- All community modules undergo validation before integration
- Backup saves before adding new modules as good practice

## Troubleshooting

### Common Issues

#### Installation
- **Module not found**: Run `pip install -r requirements.txt`
- **Provider authentication errors**: Open Settings, select the intended provider,
  and save the corresponding OpenAI or Gemini key. Existing `config.py` keys
  remain a supported fallback.
- **Python version**: Requires 3.9+ (`python --version`)
- **React says it is not built**: Install Node.js LTS, then relaunch with
  `python run_web.py --ui react`. The launcher will run the required npm install
  and build commands automatically.
- **React build fails**: Run `python run_web.py --check-frontend-tools` to check
  Node/npm against this checkout's locked dependencies. Install compatible Node.js
  LTS if needed, then retry `python run_web.py --prepare-frontend`. Alternatively,
  explicitly use `python run_web.py --ui legacy`; no automatic fallback occurs.

#### Startup Problems
- **No modules**: Check `modules/` directory exists
- **Web won't start**: Check the configured `WEB_PORT` (8357 by default) and
  confirm that another process is not already using it
- **Toolkit unavailable**: Ensure `core/toolkit/` exists
- **Local server fails connection test**: Confirm the server is running, use an
  OpenAI-compatible base URL ending in `/v1`, and verify the optional model name
  and API key required by that server

#### Performance
- **Slow responses**: Normal (10-30s for AI)
- **High memory**: Restart after long sessions
- **File issues**: Check `.backup` files

#### Platform-Specific
- **Windows encoding**: Use web interface
- **Linux paths**: Use absolute paths

### Developer Debugging

#### Debug Logging
- **API Captures**: Check `debug/api_captures/` for request/response logs
- **Error Logs**: Review `debug/logs/` for detailed error traces
- **Telemetry**: Analyze `telemetry_log.jsonl` for usage patterns

#### Combat Debugging
- **Ammunition Tracking**: Enable `AMMO_DEBUG` in `combat_manager.py`
- **Combat Flow**: Monitor turn-by-turn combat logs in debug output
- **Validation Errors**: Check AI response validation in console

#### Module Transitions
- **Cross-Module Travel**: Look for "different module" error messages
- **Chronicle Generation**: Check `campaign_summaries/` for AI summaries
- **Conversation Archives**: Review `campaign_archives/` for saved histories

### Getting Help
- Check the [GitHub Issues](https://github.com/MoonlightByte/NeverEndingQuest/issues) for known problems
- Create a new issue with your error message and system information
- Include your Python version and operating system in bug reports

## Contributing

We welcome contributions to NeverEndingQuest! This project thrives on community involvement.

### How to Contribute

#### For Developers
1. **Fork the repository** and create a feature branch
2. **Follow the code style** established in existing files
3. **Test your changes** thoroughly before submitting
4. **Update documentation** for any new features
5. **Submit a pull request** with a clear description of changes

#### For Content Creators
- **Create adventure modules** using the web module builder
- **Design graphic packs** with unique visual styles
- **Share your modules** with the community
- **Report balance issues** or suggest improvements
- **Write documentation** or tutorials

#### For Players
- **Report bugs** with detailed reproduction steps
- **Suggest features** based on your gameplay experience
- **Share feedback** on game balance and AI behavior
- **Help new players** in discussions
- **Test character classes** and abilities

### Development Setup
```bash
# Fork and clone your fork
git clone https://github.com/yourusername/NeverEndingQuest.git
cd NeverEndingQuest

# Create development environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install development dependencies
pip install -r requirements.txt
pip install pytest black flake8  # Add linting tools

# Run tests
python -m pytest

# Format code
black .
```

### Contribution Guidelines
- **Code Style**: Follow existing patterns and use meaningful variable names
- **Documentation**: Update README and docstrings for new features
- **Testing**: Add tests for new functionality when possible
- **Compatibility**: Ensure changes work on both Windows and Linux
- **Licensing**: All contributions will be under Fair Source License 1.0 (transitioning to Apache 2.0 after 5 years)

### Areas Needing Help
- **Module Toolkit** - Enhanced generators and templates
- **Graphic Packs** - More visual styles and content
- **Web Interface** - UI/UX improvements
- **Documentation** - Tutorials and guides
- **Testing** - Class mechanics validation
- **Performance** - Response time optimization
- **Accessibility** - Screen reader support
- **Localization** - Multi-language support

## License

NeverEndingQuest is licensed under the Fair Source License 1.0 with a 5-year transition to Apache 2.0.
See the LICENSE and LICENSING.md files for complete details.

### Fair Source License Summary
- ✅ **Free for personal, educational, and non-commercial use**
- ✅ **Modify and customize for your campaigns**
- ❌ **Cannot create competing commercial services**
- ⏰ **Becomes fully open source (Apache 2.0) after 5 years**

### SRD 5.2.1 Attribution

This game implements mechanics from the System Reference Document 5.2.1 ("SRD 5.2.1") by Wizards of the Coast LLC, available at https://dnd.wizards.com/resources/systems-reference-document.

The SRD 5.2.1 is licensed under the Creative Commons Attribution 4.0 International License (CC BY 4.0): https://creativecommons.org/licenses/by/4.0/legalcode

This is unofficial Fan Content and is not affiliated with, endorsed, sponsored, or approved by Wizards of the Coast LLC. NeverEndingQuest is an independent implementation compatible with 5th edition rules.

## Recent Updates

### Current Main - The Firelight Engine
The mechanical side of the game has moved, one small merged change at a time, from the
language model to a compiled rules engine. Highlights in merge order:
- **Storage, giving, coins, armor typing, the validator** (#472-#477) - the first seams: containers, hand-offs and purses as engine transactions.
- **Resources, temporary hit points, equipment deltas** (#478-#482) - hit points, slots, feature uses and quantities.
- **Effects, stats, checks and conditions** (#486-#505) - timed effects on the engine's clock, derived totals, checks and saves with roll modes, exhaustion.
- **Experience and concentration** (#506-#510); **combat hit points, concentration, saves and conditions** (#513-#519); **monster abilities** (#520-#521); **ammunition** (#515-#516).
- **Location rosters** (#522-#529, #545) - the engine keeps who is where; typed occupant actions and escort receipts.
- **Quests** (#548-#549) - quest status as an engine record.
- **SRD item pack and buying** (#550-#551) - the catalog in `data/srd/`; acquiring an item by name at a catalog price.
- **Compact context** (#554-#559) - validation evidence once per fact, the atlas built once per revision.
- **Modules** (#562-#564, #575, #578, #582, #589) - registry stub recovery, managed import with re-prefixing, module declarations, NPC dispositions, drop-in typing.
- **Charged items** (#563, #583, #585, #588, #590) - recharge rules and the clock, 74 charged items from the pack, engine-minted seeds, use in combat, and player agency when a wand cannot pay.
- **Travel** (#584, #587) - the engine world is the published modules; the engine's party follows the tracker.


### Current Main - React Player, Multi-Provider AI, and Startup Improvements

#### Player Interfaces
- **Two supported web players**: React is the default at `/play/`; `/` redirects there unless the server is explicitly started with `--ui legacy`.
- **Shared game state**: Both players connect to the same Python game engine, saves, modules, and Socket.IO events.
- **Legacy feature/layout parity**: React includes the party and initiative strips,
  character/inventory/spells/NPC/debug panels, journal, save/load/reset/settings,
  combat state, and long-running operation overlays.
- **Reconnect hydration**: React restores authoritative game state after a browser refresh or Socket.IO reconnect.

#### Startup and Frontend Build
- **React default**: Plain `python run_web.py` opens React. Use `--ui legacy` for legacy; old `--ui choose` shortcuts now open React without a menu.
- **Automatic React preparation**: When React is requested, stale or missing assets trigger `npm ci` and `npm run build` automatically.
- **Explicit recovery**: Missing prerequisites or failed builds show repair instructions without starting another player. Existing published assets and saves are preserved.
- **Windows launcher**: `launch_game.bat` defaults to React and forwards arguments, including `--ui legacy`.

#### AI Providers and Local Credentials
- **Default provider is now OpenAI (GPT-5.x)**: The cost-optimized per-call-site
  matrix (`gpt-5.6-luna`/`terra`, with `gpt-5.4`/`gpt-5.2` retained where they
  won) is the new out-of-the-box default. **Legacy (GPT-4.1) remains one toggle
  away** in Settings → AI Provider, or `MODEL_PROVIDER = "legacy"` in `config.py`.
  Nothing was removed — only the default moved. *Please report any call-site
  regression against the OpenAI default (see AI Provider Setup above); Legacy is a
  safe fallback.*
- **Provider selection in Settings**: Choose OpenAI (default), Legacy GPT-4.1, Gemini, or an OpenAI-compatible Local / Custom Server.
- **Per-call-site model matrix**: Narration, combat, validation, summaries, updates,
  and generation use provider-specific model settings selected for their task.
- **Local endpoint testing**: Save and test LM Studio, Ollama, vLLM, OpenRouter, or other compatible endpoints from the UI.
- **Secret separation**: Provider keys entered through Settings use an available OS
  credential store and are not written to `user_settings.json`; headless fallback is process-memory only.

### Version 0.3.5 - DM Voice Text-to-Speech

#### DM Voice Feature
New text-to-speech system for immersive DM narration:
- **Dual Engine Support**: Choose between free browser voices or premium OpenAI TTS
- **Browser Engine (Free)**: Uses Web Speech API with system-installed voices (English/Spanish)
- **OpenAI Engine (Paid)**: High-quality AI voices with Standard and HD model options
- **Voice Selection**: Pick from multiple voices per engine with live preview
- **Auto-play Mode**: Automatically plays DM narration as messages arrive
- **Smart Caching**: OpenAI responses cached client-side to reduce API costs on replay
- **Settings Integration**: Consolidated settings dropdown with smooth animations

#### UI/UX Improvements
- **Settings Dropdown**: Consolidated AI Images, DM Voice, and Model toggles into single dropdown
- **Accordion Animation**: Smooth expand/collapse for DM Voice settings section
- **Consistent Styling**: Unified button heights and spacing across chat interface
- **Custom Tooltips**: Styled tooltips matching existing UI patterns

### Version 0.3.0 - Token Compression System (First Iteration)

#### Token Compression System
First iteration of conversation compression technology:
- **Conversation compression**: Reduces token usage by approximately 70-90% in testing
- **Compressed system prompt**: 101K tokens → 8K tokens (~93% reduction)
- **Combat message compression**: ~70-85% compression rate
- **Validation prompt compression**: ~60-75% compression rate
- **Goal**: Enable local LLM usage in future iterations

#### Dynamic NPC Core Memory System
- **Real-time NPC Discovery**: Automatically scans all module files to build complete NPC context
- **Dynamic Context Building**: Creates comprehensive NPC presence data for AI validation
- **Location-Aware Tracking**: Knows exactly which NPCs are at each location
- **Validation Integration**: Prevents AI from hallucinating NPCs that don't exist
- **Cross-Module Consistency**: Maintains NPC continuity across different adventures

#### Bug Fixes
- Fixed debug log file growing to 3GB+ due to exponential growth bug
- Fixed level up preserving current XP (was incorrectly resetting to 0)
- Fixed atlas caching bug preventing updates from showing
- Fixed NPC healing calculations not applying correctly
- Improved file locking and save error handling

#### Performance Stats (from actual usage)
- **Main system prompt**: ~93% token reduction
- **Combat messages**: ~70-85% compression rate
- **Validation messages**: ~60-75% compression rate

This is the first iteration of the compression system designed to reduce API costs and enable future local LLM deployment.

### Version 0.2.6 - Chronicle System & Enhanced Debugging
- **Chronicle Format** - Conversation history now shows "CHRONICLE" labels for historical adventure records
- **Cross-Module Transitions** - Improved error messages guide AI when moving between modules
- **File Organization** - Better project structure with dedicated debug/ and utils/compression/ directories
- **Ammunition Tracking** - Enhanced debugging for combat ammunition management
- **Container Reconciliation** - Automatic standardization of container names and ammunition
- **MCP Integration** - Support for Playwright browser automation and Context7 documentation access

### Version 0.2.5 - Advanced Token Compression System
- **Token Compression Pipeline** - 76-82% reduction per message with parallel processing
- **Compressed Prompts** - System prompts reduced by 87-92% using @TAG notation
- **Open-Source Compatibility** - Context reduced from 100K+ to <10K tokens for local models
- **Historical Model Routing** - At that release, automatic selection between GPT-4o and mini models (superseded by the current provider-aware call-site matrix)
- **Combat Compression** - Special handling for verbose combat messages (82% reduction)
- **Telemetry System** - Comprehensive usage tracking for optimization
- **Cost Reduction** - 60-70% reduction in API costs through compression and routing
- **Local Model Support** - Verified with Gemma 4 12B via LM Studio

### Version 0.2.0 - Module Toolkit Release
- **Module Toolkit** - Complete content creation suite
- **NPC Generator** - Create NPCs with portraits and backstories
- **Monster Generator** - Build custom creatures with visuals
- **Graphic Pack System** - Manage and share visual content
- **Video Processing** - Convert videos to animated portraits
- **Style Templates** - Multiple art styles supported
- **Pack Import/Export** - Share content as ZIP files
- **Bestiary Integration** - Access complete monster compendium
- **Portrait System** - Unified hover previews across all characters

### Version 0.1.5 - Core Improvements
- **Conversation Compression** - Initial compression implementation
- **Module Architecture** - Clean separation of adventures
- **Living Summaries** - Dynamic adventure chronicles
- **Atomic Operations** - Data integrity protection
- **Manager Pattern** - Clean code architecture
- **Web Interface** - Real-time updates via SocketIO
- **Party Recruitment** - Any NPC can join adventures
- **Storage System** - Natural language inventory management

### Roadmap
- **Rules Engine** - Engine-led travel and travel time, module build-time integration, remaining item edge cases (see [The Rules Engine](#the-rules-engine))
- **Mobile Support** - Responsive web interface
- **Voice Integration** - Speech-to-text commands
- **AI Image Generation** - Scene and character art
- **Multiplayer** - Shared campaign sessions
- **Cloud Sync** - Cross-device save games
- **Additional Rulesets** - Pathfinder, OSR support
- **Workshop Integration** - Community content hub
- **Mod Support** - Custom rules and mechanics

---

**Created by MoonlightByte**
*A never-ending adventure that plays by the rules, on the Firelight Engine*

For support, bug reports, or contributions, visit our [GitHub repository](https://github.com/MoonlightByte/NeverEndingQuest).
