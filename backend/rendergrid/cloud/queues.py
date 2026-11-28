"""Task dispatch providers.

Local and SQS dispatch do NOT have the same semantics, and the code does not pretend they do:

| Aspect          | local (Postgres + Redis doorbell)          | sqs (Amazon SQS Standard)                              |
|-----------------|--------------------------------------------|--------------------------------------------------------|
| Who picks work  | Postgres `claim_next` (priority, EDF, caps) | Postgres decides what to *send*; SQS delivers it       |
| Ordering        | strict, by the SQL ORDER BY                 | none (best-effort); only next-in-line tasks are sent   |
| Duplicates      | n/a (doorbell carries no task)              | at-least-once: the same message can arrive twice       |
| In-flight       | Postgres lease (30 s, renewed)              | visibility timeout (60 s, extended while running)      |
| Acknowledge     | fenced UPDATE                               | DeleteMessage with the receipt handle of THIS receive  |
| Crash recovery  | reaper requeues an expired lease            | message reappears after visibility + reaper requeues   |
| Poison messages | n/a                                         | redrive to the DLQ after 3 receives                    |
| Offline         | yes                                         | no (needs AWS)                                         |

Postgres stays the source of truth in both modes; idempotency comes from the atomic claim and
fenced writes, so duplicate SQS deliveries are harmless.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from botocore.exceptions import BotoCoreError, ClientError

from rendergrid import queue as doorbell
from rendergrid.config import get_settings

SEMANTICS = [
    {"aspect": "Who picks work", "local": "Postgres claim_next (priority, deadline, per-job caps)",
     "sqs": "Postgres chooses what to send; SQS delivers it"},
    {"aspect": "Ordering / priority", "local": "Strict SQL ordering", "sqs": "None in SQS; only next-in-line tasks are sent"},
    {"aspect": "Duplicates", "local": "Not applicable (doorbell has no payload)",
     "sqs": "At-least-once; duplicates are harmless (atomic claim)"},
    {"aspect": "In-flight protection", "local": "Postgres lease, 30 s, renewed every 5 s",
     "sqs": "Visibility timeout 60 s, extended while running"},
    {"aspect": "Acknowledgment", "local": "Fenced Postgres update", "sqs": "DeleteMessage with this receipt handle"},
    {"aspect": "Crash recovery", "local": "Reaper requeues expired leases",
     "sqs": "Message reappears after the visibility timeout; reaper requeues the task"},
    {"aspect": "Poison messages", "local": "Not applicable", "sqs": "Moved to the DLQ after 3 receives"},
    {"aspect": "Works offline", "local": "Yes", "sqs": "No"},
]


class QueueError(RuntimeError):
    pass


@dataclass
class Delivery:
    message_id: str
    receipt: str
    task_id: uuid.UUID | None   # None → the body is not a valid RenderGrid task message (poison)
    receive_count: int
    body: str


def _err(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        e = exc.response.get("Error", {})
        return f"{e.get('Code', 'ClientError')}: {e.get('Message', '')}".strip(": ")
    return exc.__class__.__name__


def count_call(op: str) -> None:
    """Count SQS API calls per day in Redis (shown in the UI against the free-tier allowance)."""
    try:
        r = doorbell.get_redis()
        key = f"rg:sqs:calls:{datetime.now(UTC):%Y%m%d}"
        r.hincrby(key, op, 1)
        r.expire(key, 35 * 86400)   # a month of measured usage for the cost estimator
    except Exception:  # metrics must never break dispatch
        pass


def call_counts(days: int = 7) -> dict:  # days ≤ 35 (counter retention)
    r = doorbell.get_redis()
    out = {}
    for key in sorted(r.scan_iter(match="rg:sqs:calls:*")):
        out[key.rsplit(":", 1)[1]] = {k: int(v) for k, v in r.hgetall(key).items()}
    return dict(list(out.items())[-days:])


def encode(task_id: uuid.UUID, job_id: uuid.UUID) -> str:
    return json.dumps({"v": 1, "task_id": str(task_id), "job_id": str(job_id)}, separators=(",", ":"))


def decode(body: str) -> uuid.UUID | None:
    try:
        data = json.loads(body)
        if data.get("v") != 1:
            return None
        return uuid.UUID(data["task_id"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


class LocalTaskQueue:
    mode = "local"

    def notify(self, n: int = 1) -> None:
        doorbell.ring(doorbell.get_redis(), n)

    def wait(self, timeout: int = 2) -> None:
        doorbell.wait_for_bell(doorbell.get_redis(), timeout)


class SQSTaskQueue:
    mode = "sqs"
    POISON_RETRY_DELAY = 5  # seconds before an unprocessable message becomes visible again

    def __init__(self, client, task_url: str, dlq_url: str = ""):
        if not task_url:
            raise QueueError("RG_SQS_TASK_QUEUE_URL is not set")
        self.sqs, self.task_url, self.dlq_url = client, task_url, dlq_url

    def _call(self, op: str, fn, **kw):
        count_call(op)
        try:
            return fn(**kw)
        except (ClientError, BotoCoreError) as exc:
            raise QueueError(f"{op} failed: {_err(exc)}") from exc

    # -- producer (dispatcher, app role) --------------------------------------------------
    def send(self, task_id: uuid.UUID, job_id: uuid.UUID, priority: int) -> str:
        r = self._call("SendMessage", self.sqs.send_message, QueueUrl=self.task_url,
                       MessageBody=encode(task_id, job_id),
                       MessageAttributes={"priority": {"DataType": "Number", "StringValue": str(priority)}})
        return r["MessageId"]

    # -- consumer (workers, worker role) -------------------------------------------------
    def receive(self, wait_seconds: int | None = None, visibility: int | None = None) -> Delivery | None:
        s = get_settings()
        r = self._call("ReceiveMessage", self.sqs.receive_message, QueueUrl=self.task_url, MaxNumberOfMessages=1,
                       WaitTimeSeconds=s.sqs_wait_seconds if wait_seconds is None else wait_seconds,
                       VisibilityTimeout=visibility or s.sqs_visibility_seconds,
                       MessageSystemAttributeNames=["ApproximateReceiveCount"])
        msgs = r.get("Messages") or []
        if not msgs:
            return None
        m = msgs[0]
        return Delivery(m["MessageId"], m["ReceiptHandle"], decode(m.get("Body", "")),
                        int(m.get("Attributes", {}).get("ApproximateReceiveCount", 1)), m.get("Body", "")[:500])

    def ack(self, receipt: str) -> None:
        self._call("DeleteMessage", self.sqs.delete_message, QueueUrl=self.task_url, ReceiptHandle=receipt)

    def extend(self, receipt: str, seconds: int | None = None) -> None:
        self._call("ChangeMessageVisibility", self.sqs.change_message_visibility, QueueUrl=self.task_url,
                   ReceiptHandle=receipt, VisibilityTimeout=seconds or get_settings().sqs_visibility_seconds)

    def release(self, receipt: str, delay_seconds: int = 0) -> None:
        """Make a received message visible again (counts towards maxReceiveCount)."""
        self._call("ChangeMessageVisibility", self.sqs.change_message_visibility, QueueUrl=self.task_url,
                   ReceiptHandle=receipt, VisibilityTimeout=delay_seconds)

    # -- monitoring and dead letters (app role) ------------------------------------------------
    def stats(self) -> dict:
        out = {}
        for name, url in (("tasks", self.task_url), ("dlq", self.dlq_url)):
            if not url:
                continue
            a = self._call("GetQueueAttributes", self.sqs.get_queue_attributes, QueueUrl=url,
                           AttributeNames=["All"])["Attributes"]
            out[name] = {
                "name": url.rsplit("/", 1)[-1], "visible": int(a.get("ApproximateNumberOfMessages", 0)),
                "in_flight": int(a.get("ApproximateNumberOfMessagesNotVisible", 0)),
                "delayed": int(a.get("ApproximateNumberOfMessagesDelayed", 0)),
                "visibility_timeout_s": int(a.get("VisibilityTimeout", 0)),
                "retention_s": int(a.get("MessageRetentionPeriod", 0)),
                "long_poll_s": int(a.get("ReceiveMessageWaitTimeSeconds", 0)),
                "encrypted": a.get("SqsManagedSseEnabled") == "true" or "KmsMasterKeyId" in a,
                "max_receive_count": int(json.loads(a["RedrivePolicy"])["maxReceiveCount"]) if "RedrivePolicy" in a else None,
            }
        return out

    def dlq_peek(self, limit: int = 10) -> list[dict]:
        """Look at dead letters without consuming them (visibility 0)."""
        if not self.dlq_url:
            return []
        r = self._call("ReceiveMessage", self.sqs.receive_message, QueueUrl=self.dlq_url,
                       MaxNumberOfMessages=min(limit, 10), VisibilityTimeout=0, WaitTimeSeconds=1,
                       MessageSystemAttributeNames=["ApproximateReceiveCount", "SentTimestamp"])
        return [{"message_id": m["MessageId"], "body": m.get("Body", "")[:500], "valid_task": decode(m.get("Body", "")) is not None,
                 "receive_count": int(m["Attributes"].get("ApproximateReceiveCount", 0)),
                 "sent_at": datetime.fromtimestamp(int(m["Attributes"]["SentTimestamp"]) / 1000, UTC).isoformat()}
                for m in r.get("Messages", [])]

    def _dlq_find(self, message_id: str) -> dict | None:
        for _ in range(3):
            r = self._call("ReceiveMessage", self.sqs.receive_message, QueueUrl=self.dlq_url, MaxNumberOfMessages=10,
                           VisibilityTimeout=20, WaitTimeSeconds=1)
            found = None
            for m in r.get("Messages", []):
                if m["MessageId"] == message_id:
                    found = m
                else:  # put the others back immediately
                    self._call("ChangeMessageVisibility", self.sqs.change_message_visibility, QueueUrl=self.dlq_url,
                               ReceiptHandle=m["ReceiptHandle"], VisibilityTimeout=0)
            if found:
                return found
        return None

    def dlq_redrive(self, message_id: str) -> str:
        """Move one dead letter back to the task queue (send a copy, then delete the original)."""
        m = self._dlq_find(message_id)
        if m is None:
            raise QueueError("message not found in the DLQ (it may be in flight; retry in 20 s)")
        new_id = self._call("SendMessage", self.sqs.send_message, QueueUrl=self.task_url, MessageBody=m["Body"])["MessageId"]
        self._call("DeleteMessage", self.sqs.delete_message, QueueUrl=self.dlq_url, ReceiptHandle=m["ReceiptHandle"])
        return new_id

    def dlq_delete(self, message_id: str) -> None:
        m = self._dlq_find(message_id)
        if m is None:
            raise QueueError("message not found in the DLQ")
        self._call("DeleteMessage", self.sqs.delete_message, QueueUrl=self.dlq_url, ReceiptHandle=m["ReceiptHandle"])

    def send_poison_test(self) -> str:
        """Demo: a message that is not a valid task. Workers cannot process it, so after
        3 receives SQS moves it to the DLQ by itself."""
        body = json.dumps({"v": 0, "test": "poison message for the dead-letter demo",
                           "sent": datetime.now(UTC).isoformat()})
        return self._call("SendMessage", self.sqs.send_message, QueueUrl=self.task_url, MessageBody=body)["MessageId"]

    def round_trip(self) -> dict:
        """Send → receive → verify → delete one message on the DLQ (workers never read the DLQ)."""
        import time
        marker = uuid.uuid4().hex
        t = time.perf_counter()
        try:
            self._call("SendMessage", self.sqs.send_message, QueueUrl=self.dlq_url,
                       MessageBody=json.dumps({"v": 0, "diagnostic": marker}))
            send_ms = round((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            m = None
            for _ in range(5):
                r = self._call("ReceiveMessage", self.sqs.receive_message, QueueUrl=self.dlq_url, MaxNumberOfMessages=10,
                               VisibilityTimeout=10, WaitTimeSeconds=2)
                for x in r.get("Messages", []):
                    if marker in x.get("Body", ""):
                        m = x
                    else:
                        self._call("ChangeMessageVisibility", self.sqs.change_message_visibility, QueueUrl=self.dlq_url,
                                   ReceiptHandle=x["ReceiptHandle"], VisibilityTimeout=0)
                if m:
                    break
            receive_ms = round((time.perf_counter() - t) * 1000)
            if m is None:
                return {"ok": False, "error": "sent message was not received back", "send_ms": send_ms}
            t = time.perf_counter()
            self._call("DeleteMessage", self.sqs.delete_message, QueueUrl=self.dlq_url, ReceiptHandle=m["ReceiptHandle"])
            return {"ok": True, "send_ms": send_ms, "receive_ms": receive_ms,
                    "delete_ms": round((time.perf_counter() - t) * 1000), "queue": self.dlq_url.rsplit("/", 1)[-1]}
        except QueueError as exc:
            return {"ok": False, "error": str(exc)}


_queue = None


def get_queue():
    """The configured dispatch provider. Local mode never constructs an AWS client."""
    global _queue
    if _queue is None:
        s = get_settings()
        if s.queue_mode == "sqs":
            from rendergrid.cloud.credentials import session
            _queue = SQSTaskQueue(session().client("sqs"), s.sqs_task_queue_url, s.sqs_dlq_url)
        else:
            _queue = LocalTaskQueue()
    return _queue


def reset_queue() -> None:
    global _queue
    _queue = None
