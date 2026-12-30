"""Versioned draft state, scoped by office.

Two stores share one contract and one test suite:

- `InMemoryStore`: the offline double used by the local demo.
- `DynamoStore`: one on-demand DynamoDB table with conditional writes.

Every method takes the office first. The office is part of the key, so a
lookup with another office's draft ID finds nothing. This is application-level
isolation: the Lambda role can read the whole table, and the code is what keeps
offices apart.

Each commit is atomic and conditional. A stale edit, a second approval or an
export of an unapproved version fails the condition and raises `StoreConflict`.
"""

import copy
import json
import threading

PENDING = "pending_review"
APPROVED = "approved"
REJECTED = "rejected"


class StoreConflict(Exception):
    """A conditional write failed. The caller's view of the draft is out of date."""


def new_meta(office, draft_id, created_at):
    return {
        "office": office,
        "draft_id": draft_id,
        "current_version": 1,
        "status": PENDING,
        "approved_version": None,
        "reviewed_by": None,
        "reviewed_at": None,
        "export_count": 0,
        "created_at": created_at,
        "updated_at": created_at,
    }


def _pk(office):
    return f"OFFICE#{office}"


def _meta_sk(draft_id):
    return f"DRAFT#{draft_id}#META"


def _version_sk(draft_id, version):
    return f"DRAFT#{draft_id}#V#{version:05d}"


def _audit_prefix(draft_id):
    return f"DRAFT#{draft_id}#AUDIT#"


def _audit_sk(draft_id, audit):
    return f"{_audit_prefix(draft_id)}{audit['at']}#{audit['event_id']}"


class InMemoryStore:
    def __init__(self):
        self._items = {}
        self._lock = threading.Lock()

    def _put(self, office, sort_key, value):
        self._items[(_pk(office), sort_key)] = copy.deepcopy(value)

    def _get(self, office, sort_key):
        return copy.deepcopy(self._items.get((_pk(office), sort_key)))

    def create_draft(self, office, draft_id, meta, version_doc, audit):
        with self._lock:
            if (_pk(office), _meta_sk(draft_id)) in self._items:
                raise StoreConflict("draft already exists")
            self._put(office, _meta_sk(draft_id), meta)
            self._put(office, _version_sk(draft_id, 1), version_doc)
            self._put(office, _audit_sk(draft_id, audit), audit)

    def get_meta(self, office, draft_id):
        with self._lock:
            return self._get(office, _meta_sk(draft_id))

    def get_version(self, office, draft_id, version):
        with self._lock:
            return self._get(office, _version_sk(draft_id, version))

    def list_audit(self, office, draft_id):
        prefix = _audit_prefix(draft_id)
        with self._lock:
            keys = sorted(key for key in self._items if key[0] == _pk(office) and key[1].startswith(prefix))
            return [copy.deepcopy(self._items[key]) for key in keys]

    def commit_edit(self, office, draft_id, expected_version, version_doc, audit):
        with self._lock:
            meta = self._items.get((_pk(office), _meta_sk(draft_id)))
            if meta is None or meta["current_version"] != expected_version:
                raise StoreConflict("the draft changed since this version was loaded")
            meta.update(
                current_version=expected_version + 1,
                status=PENDING,
                approved_version=None,
                reviewed_by=None,
                reviewed_at=None,
                updated_at=audit["at"],
            )
            self._put(office, _version_sk(draft_id, expected_version + 1), version_doc)
            self._put(office, _audit_sk(draft_id, audit), audit)

    def commit_review(self, office, draft_id, expected_version, status, reviewer, at, audit):
        with self._lock:
            meta = self._items.get((_pk(office), _meta_sk(draft_id)))
            if meta is None or meta["current_version"] != expected_version or meta["status"] != PENDING:
                raise StoreConflict("the draft is not awaiting review at this version")
            meta.update(
                status=status,
                approved_version=expected_version if status == APPROVED else None,
                reviewed_by=reviewer,
                reviewed_at=at,
                updated_at=at,
            )
            self._put(office, _audit_sk(draft_id, audit), audit)

    def commit_export(self, office, draft_id, expected_version, audit):
        with self._lock:
            meta = self._items.get((_pk(office), _meta_sk(draft_id)))
            if (
                meta is None
                or meta["status"] != APPROVED
                or meta["approved_version"] != expected_version
                or meta["current_version"] != expected_version
            ):
                raise StoreConflict("only the current approved version can be exported")
            meta["export_count"] += 1
            meta["updated_at"] = audit["at"]
            self._put(office, _audit_sk(draft_id, audit), audit)


class DynamoStore:
    """DynamoDB single-table store. `client` is a boto3 DynamoDB client."""

    def __init__(self, client, table_name):
        self._client = client
        self._table = table_name

    # Item encoding: keys and the attributes used in conditions are native
    # DynamoDB types. Whole documents are stored as one JSON string.

    def _key(self, office, sort_key):
        return {"pk": {"S": _pk(office)}, "sk": {"S": sort_key}}

    def _doc_item(self, office, sort_key, document):
        item = self._key(office, sort_key)
        item["doc"] = {"S": json.dumps(document, ensure_ascii=False)}
        return item

    def _meta_item(self, meta):
        item = self._key(meta["office"], _meta_sk(meta["draft_id"]))
        item.update(
            draft_id={"S": meta["draft_id"]},
            office={"S": meta["office"]},
            current_version={"N": str(meta["current_version"])},
            status={"S": meta["status"]},
            approved_version={"N": str(meta["approved_version"] or 0)},
            reviewed_by={"S": meta["reviewed_by"] or ""},
            reviewed_at={"S": meta["reviewed_at"] or ""},
            export_count={"N": str(meta["export_count"])},
            created_at={"S": meta["created_at"]},
            updated_at={"S": meta["updated_at"]},
        )
        return item

    @staticmethod
    def _meta_from_item(item):
        approved = int(item["approved_version"]["N"])
        return {
            "office": item["office"]["S"],
            "draft_id": item["draft_id"]["S"],
            "current_version": int(item["current_version"]["N"]),
            "status": item["status"]["S"],
            "approved_version": approved or None,
            "reviewed_by": item["reviewed_by"]["S"] or None,
            "reviewed_at": item["reviewed_at"]["S"] or None,
            "export_count": int(item["export_count"]["N"]),
            "created_at": item["created_at"]["S"],
            "updated_at": item["updated_at"]["S"],
        }

    def _transact(self, items):
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as error:
            raise StoreConflict("a conditional write was rejected") from error

    def _put(self, item, must_be_new=True):
        put = {"TableName": self._table, "Item": item}
        if must_be_new:
            put["ConditionExpression"] = "attribute_not_exists(pk)"
        return {"Put": put}

    def create_draft(self, office, draft_id, meta, version_doc, audit):
        self._transact(
            [
                self._put(self._meta_item(meta)),
                self._put(self._doc_item(office, _version_sk(draft_id, 1), version_doc)),
                self._put(self._doc_item(office, _audit_sk(draft_id, audit), audit)),
            ]
        )

    def get_meta(self, office, draft_id):
        response = self._client.get_item(
            TableName=self._table, Key=self._key(office, _meta_sk(draft_id)), ConsistentRead=True
        )
        item = response.get("Item")
        return self._meta_from_item(item) if item else None

    def get_version(self, office, draft_id, version):
        response = self._client.get_item(
            TableName=self._table, Key=self._key(office, _version_sk(draft_id, version)), ConsistentRead=True
        )
        item = response.get("Item")
        return json.loads(item["doc"]["S"]) if item else None

    def list_audit(self, office, draft_id):
        response = self._client.query(
            TableName=self._table,
            KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
            ExpressionAttributeValues={":pk": {"S": _pk(office)}, ":prefix": {"S": _audit_prefix(draft_id)}},
            ConsistentRead=True,
        )
        return [json.loads(item["doc"]["S"]) for item in response.get("Items", [])]

    def commit_edit(self, office, draft_id, expected_version, version_doc, audit):
        self._transact(
            [
                {
                    "Update": {
                        "TableName": self._table,
                        "Key": self._key(office, _meta_sk(draft_id)),
                        "ConditionExpression": "attribute_exists(pk) AND current_version = :expected",
                        "UpdateExpression": (
                            "SET current_version = :next, #status = :pending, approved_version = :zero, "
                            "reviewed_by = :empty, reviewed_at = :empty, updated_at = :at"
                        ),
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":expected": {"N": str(expected_version)},
                            ":next": {"N": str(expected_version + 1)},
                            ":pending": {"S": PENDING},
                            ":zero": {"N": "0"},
                            ":empty": {"S": ""},
                            ":at": {"S": audit["at"]},
                        },
                    }
                },
                self._put(self._doc_item(office, _version_sk(draft_id, expected_version + 1), version_doc)),
                self._put(self._doc_item(office, _audit_sk(draft_id, audit), audit)),
            ]
        )

    def commit_review(self, office, draft_id, expected_version, status, reviewer, at, audit):
        self._transact(
            [
                {
                    "Update": {
                        "TableName": self._table,
                        "Key": self._key(office, _meta_sk(draft_id)),
                        "ConditionExpression": (
                            "attribute_exists(pk) AND current_version = :expected AND #status = :pending"
                        ),
                        "UpdateExpression": (
                            "SET #status = :status, approved_version = :approved, "
                            "reviewed_by = :reviewer, reviewed_at = :at, updated_at = :at"
                        ),
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":expected": {"N": str(expected_version)},
                            ":pending": {"S": PENDING},
                            ":status": {"S": status},
                            ":approved": {"N": str(expected_version if status == APPROVED else 0)},
                            ":reviewer": {"S": reviewer},
                            ":at": {"S": at},
                        },
                    }
                },
                self._put(self._doc_item(office, _audit_sk(draft_id, audit), audit)),
            ]
        )

    def commit_export(self, office, draft_id, expected_version, audit):
        self._transact(
            [
                {
                    "Update": {
                        "TableName": self._table,
                        "Key": self._key(office, _meta_sk(draft_id)),
                        "ConditionExpression": (
                            "attribute_exists(pk) AND #status = :approved "
                            "AND approved_version = :expected AND current_version = :expected"
                        ),
                        "UpdateExpression": "SET export_count = export_count + :one, updated_at = :at",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":approved": {"S": APPROVED},
                            ":expected": {"N": str(expected_version)},
                            ":one": {"N": "1"},
                            ":at": {"S": audit["at"]},
                        },
                    }
                },
                self._put(self._doc_item(office, _audit_sk(draft_id, audit), audit)),
            ]
        )
