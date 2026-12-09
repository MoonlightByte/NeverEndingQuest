"""Guarded in-process diary exchange. This module has no native client."""

from __future__ import annotations

import json
from dataclasses import dataclass
from threading import Lock
from typing import Mapping

from core.npc.diary_contracts import DiaryAttemptToken, DiaryContractError, WriterRequest
from core.npc.diary_driver import DiarySendFailure
from core.npc.diary_store import (
    DiaryReadStatus,
    DiaryWriteStatus,
    _invalid_constant,
    _unique_object,
)
from core.npc.diary_writer_request import candidate_messages


@dataclass(frozen=True)
class FakeDiaryCall:
    token: DiaryAttemptToken
    epoch: str
    messages: tuple[tuple[str, str], ...]


class FakeDiaryTransport:
    """Scripted JSON replies or simulated failures, with the actual fake entries."""

    def __init__(self, replies: Mapping[str, str | DiarySendFailure]):
        self._replies = dict(replies)
        for owner, reply in self._replies.items():
            if (type(owner) is not str or not owner
                    or (type(reply) is not str and type(reply) is not DiarySendFailure)):
                raise ValueError("Each fake response needs a resolved owner and JSON or a failure")
        self._lock = Lock()
        self._calls = []

    @property
    def calls(self) -> tuple[FakeDiaryCall, ...]:
        with self._lock:
            return tuple(self._calls)

    def _exchange(self, call: FakeDiaryCall):
        with self._lock:
            self._calls.append(call)
            reply = self._replies.get(call.token.owner_id, DiarySendFailure.UNKNOWN_DELIVERY)
        if type(reply) is DiarySendFailure:
            return reply
        try:
            return json.loads(reply, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            return None


class _FakeSender:
    def __init__(self, *, transport, trial, cut, policy, store, current_epoch):
        if type(transport) is not FakeDiaryTransport:
            raise TypeError("An explicit in-process diary fake is required")
        self._transport = transport
        self._trial = trial
        self._cut = cut
        self._policy = policy
        self._store = store
        self._current_epoch = current_epoch

    def __call__(self, request: WriterRequest, token: DiaryAttemptToken, epoch: str, deadline: float):
        if (not isinstance(token, DiaryAttemptToken)
                or token.count != 1
                or epoch != self._policy.squeeze.publication_epoch
                or not self._trial.can_prepare(self._cut, token.owner_id, deadline)):
            return DiarySendFailure.NOT_SENT
        try:
            messages = candidate_messages(request)
        except (DiaryContractError, TypeError, ValueError, RecursionError):
            return DiarySendFailure.NOT_SENT

        # Re-read the revision and head after rendering.
        diary = self._store.get_diary(token.owner_id, deadline=deadline)
        if (diary.status not in (DiaryReadStatus.OK, DiaryReadStatus.EMPTY)
                or diary.diary.get("revision") != request["baseDiaryRevision"]):
            return DiarySendFailure.NOT_SENT
        head = self._store.oldest_pending_receipt(token.owner_id, deadline=deadline)
        if (head.status != DiaryWriteStatus.OK
                or request["companion"]["identity"]["id"] != token.owner_id
                or not self._policy.accepts_claim(head.value, request["boundary"], token)
                or not head.value["source"]
                or any(request[key] != value for key, value in head.value["source"].items())):
            return DiarySendFailure.NOT_SENT
        call = FakeDiaryCall(token, epoch, messages)
        return self._trial._fake_handoff(
            self._cut, token, epoch, deadline, self._current_epoch,
            lambda: self._transport._exchange(call),
        )
