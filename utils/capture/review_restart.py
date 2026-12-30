"""One optional prefix of a fresh review, inside the original turn only."""
import copy
import json
import time
import threading
from contextvars import ContextVar

current = ContextVar("review_restart", default=None)


class StopRestart(BaseException):
    """Unwind to the original stock result, past advisory Exception handlers."""


def active():
    review = current.get()
    return bool(review and review.stock)


def eligible(roll, *, kept, continuation, check_note, failed, campaign, quest_note, combat):
    return (roll.get("pending") is False and roll.get("settled") is False
            and not any((kept, continuation, check_note, failed, campaign, quest_note, combat,
                         roll.get("settlement"), roll.get("readerUnavailable"), roll.get("providerError"))))


class ReviewRestart:
    """Local to one invocation. Failure evidence belongs to the live turn."""

    def __init__(self, scope, epoch):
        self.scope = scope
        self.epoch = epoch
        self.operation = scope.operation_id
        self.first = None
        self.history = {}
        self.voices = {}
        self.blocked = False
        self.stock = None
        self.deadline = None
        self.drafts = 0
        self.sends = 0

    def owned(self):
        from utils.capture.live_provider_call import game_epoch, get_live_provider_scope
        s = self.scope
        try:
            if s.provider_failed.is_set() is not False:
                return False
        except Exception:
            return False
        return (get_live_provider_scope() is s and s.operation_id == self.operation
                and game_epoch() == self.epoch and s.purpose == "turn" and not s.is_superseded()
                and s.controls_open and s.phase == "PRE_MUTATION"
                and not s.accepted and not s.reply_shown)

    def begin(self, stock):
        s = self.scope
        if (self.stock or self.blocked or self.first is None or not self.owned()
                or s.shared_quiet_retry_used or s.turn_resends or s.travel_second_opinion_used
                or s.ceiling - s.provider_generations < 2):
            return False
        # No inferred defaults for a damaged roll ledger or a stale search delivery.
        from core.managers import checks_state, search_here
        try:
            ledger = checks_state.search_state()
            if (ledger is None or ledger["pending"] or ledger["results"] or "pendingRest" in ledger
                    or search_here.acknowledgments_due()):
                return False
        except Exception:
            return False
        from utils.capture.multi_model_capture import _capture_enabled
        if _capture_enabled():
            # Shadow requests would be outside the four-call allowance.
            return False
        self.scope.restart_owner = threading.get_ident()
        self.stock = stock
        self.deadline = time.monotonic() + 30
        return True

    def check(self):
        if self.stock and (self.blocked or not self.owned() or time.monotonic() >= self.deadline):
            raise StopRestart()

    def remember(self, role, source, prepared):
        # Only the first rendering of the accepted turn. A later cache hit
        # (or miss) must never replace what the two roles originally saw.
        if not self.stock and not self.blocked and role not in self.history:
            try:
                self.history[role] = copy.deepcopy((source, prepared))
            except Exception:
                self.blocked = True

    def reuse(self, role, source):
        self.check()
        if role not in self.history:
            raise StopRestart()
        original, prepared = self.history[role]
        if source[:len(original)] != original:
            raise StopRestart()
        tail = source[len(original):]
        # T067 appends the latest rejected draft and corrections. T065
        # attaches its candidate and review facts *after* this prefix.
        if tail and (role != "T067" or self.drafts != 1):
            raise StopRestart()
        return copy.deepcopy(prepared) + tail

    def packet(self, task, scope, messages, options):
        """Freeze resolved provider inputs. Only the accounting id is per send."""
        if scope is not self.scope or task not in ("T067", "T065"):
            self.blocked = True
        if not self.stock:
            if self.first is None and task == "T067" and not self.blocked:
                try:
                    self.first = copy.deepcopy((messages, options))
                except Exception:
                    self.blocked = True
            return messages, options

        self.check()
        if self.drafts == 0 and task != "T067":
            raise StopRestart()
        reserve = 2 if task == "T067" else 1
        if (self.sends + reserve > 4 or scope.provider_generations + reserve > scope.ceiling):
            raise StopRestart()
        if task == "T067":
            self.drafts += 1
            if self.drafts > 2:
                raise StopRestart()
            if self.drafts == 1:
                original, params = copy.deepcopy(self.first)
                if "_usage_invocation_id" in options:
                    params["_usage_invocation_id"] = options["_usage_invocation_id"]
                try:
                    same = json.dumps((original, params)) == json.dumps((messages, options))
                except (ValueError, TypeError):
                    same = False
                if not same:
                    raise StopRestart()
                messages, options = original, params
        self.sends += 1
        return messages, options
