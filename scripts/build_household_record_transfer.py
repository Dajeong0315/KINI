"""Offline, fail-closed H2 -> H1 record proposal. No DB/network access.

Private input/output must stay outside Git. Allocations must come from the real
DB allocators in the writer transaction; no max+1 calculation is performed.
SQL is deliberately gated until native rehearsal and backup checks are supplied.
"""
from copy import deepcopy
from decimal import Decimal
import base64
import hashlib
import json
import re
from uuid import UUID, uuid5

SOURCE = "H000002"
TARGET = "H000001"
MEMBERS = {"M000005":"M000001", "M000006":"M000002",
           "M000007":"M000003", "M000008":"M000004"}
TABLES = ("members", "recommendations", "cooking_sessions", "meals",
          "external_meals", "external_meal_members")
PREFIXES = {"recommendations":"RC", "candidates":"CA", "cooking_sessions":"CS",
            "meals":"ME", "external_meals":"EM", "meal_sessions":"MS"}
SCALES = {"ME001316":("M000005", "2026-12-07", "dinner", "돈까스", Decimal("0.5")),
          "ME001305":("M000007", "2026-12-10", "lunch", "리조또", Decimal("0.5"))}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def fail(condition, message):
    if not condition:
        raise ValueError(message)


def nonce(namespace, kind, old):
    raw = uuid5(UUID(namespace), kind + "/" + old).bytes
    return "N" + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def amount(value, factor):
    if value is None:
        return None
    fail(isinstance(value, (int, float, Decimal)) and not isinstance(value, bool), "invalid numeric amount")
    return float(Decimal(str(value)) * factor)


def member_refs(value):
    """Only declared live member roles; never rewrite arbitrary strings/evidence."""
    if isinstance(value, list):
        return [member_refs(v) for v in value]
    if not isinstance(value, dict):
        return deepcopy(value)
    result = {}
    for key, item in value.items():
        if key == "member_id" and item is not None:
            fail(item in MEMBERS, "unknown H2 member role")
            result[key] = MEMBERS[item]
        elif key == "participant_ids":
            fail(isinstance(item, list) and all(v in MEMBERS for v in item), "unknown participant role")
            result[key] = [MEMBERS[v] for v in item]
        elif key in {"evidence", "source_snapshot", "original"}:
            result[key] = deepcopy(item)
        else:
            result[key] = member_refs(item)
    return result


def existing_meal_session_links(snapshot):
    """Reuse an existing H1 meal group when source group merges into that group."""
    source, target = snapshot["tables"][SOURCE], snapshot["tables"][TARGET]
    slots = {(r["member_id"],r["meal_date"],r["meal_slot"]):r for r in target["meals"]}
    links = {}
    for row in source["meals"]:
        group = row.get("meal_session_id")
        old = slots.get((MEMBERS[row["member_id"]],row["meal_date"],row["meal_slot"]))
        if group and old and old.get("meal_session_id"):
            fail(group not in links or links[group] == old["meal_session_id"],
                 "source meal group overlaps distinct H1 groups")
            links[group] = old["meal_session_id"]
    return links


def required_recipe_ids(snapshot):
    """Physical recipes touched by copied cooking or new/merged meal validation."""
    source, target = snapshot["tables"][SOURCE], snapshot["tables"][TARGET]
    slots = {(r["member_id"],r["meal_date"],r["meal_slot"]):r for r in target["meals"]}
    identifiers = {r.get("recipe_ref", {}).get("id") for r in source["cooking_sessions"]}
    for row in source["meals"]:
        old = slots.get((MEMBERS[row["member_id"]],row["meal_date"],row["meal_slot"]))
        identifiers.update(item.get("recipe_id") for item in row["items"])
        if old:
            identifiers.update(item.get("recipe_id") for item in old["items"])
    return sorted(value for value in identifiers if value)


def recipe_import_blockers(snapshot):
    required = required_recipe_ids(snapshot)
    availability = snapshot.get("recipe_availability")
    if not isinstance(availability, dict) or any(type(availability.get(key)) is not bool for key in required):
        return ["recipe_availability_unverified"], []
    missing = [key for key in required if not availability[key]]
    return (["archived_recipe_copy_requires_user_decision"] if missing else []), missing


def required_allocations(snapshot):
    source, target = snapshot["tables"][SOURCE], snapshot["tables"][TARGET]
    slots = {(r["member_id"], r["meal_date"], r["meal_slot"]) for r in target["meals"]}
    reused_groups = existing_meal_session_links(snapshot)
    return {
        "recommendations": [r["id"] for r in source["recommendations"]],
        "candidates": sorted({c["id"] for r in source["recommendations"] for c in r["candidates"]}),
        "cooking_sessions": [r["id"] for r in source["cooking_sessions"]],
        "external_meals": [r["id"] for r in source["external_meals"]],
        "meals": [r["id"] for r in source["meals"] if (MEMBERS[r["member_id"]], r["meal_date"], r["meal_slot"]) not in slots],
        "meal_sessions": sorted({r["meal_session_id"] for r in source["meals"] if r.get("meal_session_id") and r["meal_session_id"] not in reused_groups}),
    }


def build(snapshot, allocations, namespace):
    UUID(namespace)
    fail(snapshot.get("identity_contract") == "canonical_short_n23_v1", "fresh canonical short/N23 contract required")
    source, target = snapshot["tables"][SOURCE], snapshot["tables"][TARGET]
    for account, tables in ((SOURCE, source), (TARGET, target)):
        fail(set(TABLES) <= set(tables), "missing scoped source tables")
        for table in TABLES:
            fail(all(row["account_id"] == account for row in tables[table]), "snapshot account mismatch")
            identities = [(r["meal_id"],r["member_id"]) if table == "external_meal_members" else r["id"] for r in tables[table]]
            fail(len(set(identities)) == len(identities), "duplicate source row identity")
        slots = [(r["member_id"],r["meal_date"],r["meal_slot"]) for r in tables["meals"]]
        fail(len(set(slots)) == len(slots), "duplicate source meal slot")
    fail(set(MEMBERS) <= {r["id"] for r in source["members"]}, "missing source members")
    fail(set(MEMBERS.values()) <= {r["id"] for r in target["members"]}, "missing target members")
    for tables in (source, target):
        for row in tables["cooking_sessions"]:
            fail(bool(re.fullmatch(r"CS[0-9]{6}", row["id"])), "noncanonical cooking ID")
            fail(bool(re.fullmatch(r"N[A-Za-z0-9_-]{21}[AQgw]", row.get("request_key", ""))), "noncanonical cooking nonce")
        for row in tables["recommendations"]:
            fail(bool(re.fullmatch(r"RC[0-9]{6}", row["id"])), "noncanonical recommendation ID")
            fail(bool(re.fullmatch(r"N[A-Za-z0-9_-]{21}[AQgw]", row.get("request_key", ""))), "noncanonical recommendation nonce")
            fail(all(re.fullmatch(r"CA[0-9]{6}", c["id"]) for c in row["candidates"]), "noncanonical candidate ID")
    all_candidates = [c["id"] for tables in (source,target) for r in tables["recommendations"] for c in r["candidates"]]
    fail(len(set(all_candidates)) == len(all_candidates), "duplicate canonical candidate identity")
    requirements = required_allocations(snapshot)
    maps = {}
    allocated = set()
    occupied = {r["id"] for tables in (source, target) for table in TABLES for r in tables[table] if "id" in r}
    occupied |= {c["id"] for tables in (source, target) for r in tables["recommendations"] for c in r["candidates"]}
    occupied |= {r["meal_session_id"] for tables in (source, target) for r in tables["meals"] if r.get("meal_session_id")}
    for kind, old_ids in requirements.items():
        mapping = allocations.get(kind, {})
        fail(set(mapping) == set(old_ids), "allocation scope mismatch: " + kind)
        for identifier in mapping.values():
            fail(bool(re.fullmatch(PREFIXES[kind] + r"[0-9]{6}", identifier)), "allocation prefix mismatch")
            fail(identifier not in occupied and identifier not in allocated, "allocation collision")
            allocated.add(identifier)
        maps[kind] = dict(mapping)
    maps["meal_sessions"].update(existing_meal_session_links(snapshot))
    inserts = {table: [] for table in TABLES if table != "members"}
    updates = []
    for row in source["recommendations"]:
        new = member_refs(row)
        new.update(id=maps["recommendations"][row["id"]], account_id=TARGET,
                   request_key=nonce(namespace, "recommendation", row["id"]))
        for candidate in new["candidates"]:
            candidate["id"] = maps["candidates"][candidate["id"]]
        if row.get("selected_candidate_id"):
            new["selected_candidate_id"] = maps["candidates"][row["selected_candidate_id"]]
        inserts["recommendations"].append(new)
    slots = {(r["member_id"], r["meal_date"], r["meal_slot"]): r for r in target["meals"]}
    meal_map = {}
    for row in source["meals"]:
        old = slots.get((MEMBERS[row["member_id"]], row["meal_date"], row["meal_slot"]))
        meal_map[row["id"]] = old["id"] if old else maps["meals"][row["id"]]
    for row in source["cooking_sessions"]:
        new = member_refs(row)
        new.update(id=maps["cooking_sessions"][row["id"]], account_id=TARGET,
                   request_key=nonce(namespace, "cooking", row["id"]))
        if row.get("recommendation_id"):
            new["recommendation_id"] = maps["recommendations"][row["recommendation_id"]]
        review = new["review"]
        # Re-key stored opaque lines while retaining canonical L references.
        # Final N23 storage is decoded by cooking_storage._line_keys/runtime_key
        # into UUID wire IDs. Persisting UUID text here would bypass the declared
        # final server-nonce storage contract, rather than repair the API boundary.
        if "line_keys" in review:
            review["line_keys"] = {key: nonce(namespace, "line/" + row["id"], key) for key in review["line_keys"]}
        if row["status"] == "active":
            fail("confirmation" not in review, "active source has confirmation; separate review required")
            fail(not review.get("plan"), "active source plan requires separate H1 confirmation preserving nutrition evidence")
            review.pop("plan", None)
        else:
            fail(row["status"] == "completed", "unexpected cooking status")
            if "plan" in review:
                review["plan"].pop("confirmation_hash", None)
            confirmation = review.get("confirmation")
            if confirmation:
                confirmation["inventory_event_ids"] = []
                for usage in confirmation.get("usage", []):
                    usage.pop("inventory_exact", None)
                for portion in confirmation.get("portions", []):
                    for ingredient in portion.get("ingredients", []):
                        ingredient.pop("inventory_exact", None)
                confirmation["inventory_pending"] = []
                confirmation["meal_record_ids"] = [meal_map[v] for v in confirmation.get("meal_record_ids", [])]
                confirmation["request_key"] = nonce(namespace, "cooking-review", row["id"])
                if "meal_request_key" in confirmation:
                    confirmation["meal_request_key"] = nonce(namespace, "cooking-eat", row["id"])
                # A new snapshot fingerprint is not a replay of source approval.
                confirmation["payload_hash"] = digest({k:v for k,v in confirmation.items() if k != "payload_hash"})
        inserts["cooking_sessions"].append(new)
    request_map = {}
    for original, copied in zip(source["cooking_sessions"], inserts["cooking_sessions"]):
        if original.get("request_key"):
            request_map[original["request_key"]] = copied["request_key"]
        old_review = original.get("review", {}).get("confirmation", {})
        new_review = copied.get("review", {}).get("confirmation", {})
        for field in ("request_key", "meal_request_key"):
            if field in old_review:
                request_map[old_review[field]] = new_review[field]
    for row in source["meals"]:
        key = (MEMBERS[row["member_id"]], row["meal_date"], row["meal_slot"])
        old = slots.get(key)
        new = deepcopy(old if old else row)
        factor = Decimal(1)
        if row["id"] in SCALES:
            member, date, slot, name, factor = SCALES[row["id"]]
            fail((row["member_id"], row["meal_date"], row["meal_slot"]) == (member,date,slot), "approved scale identity drift")
            fail(len(row["items"]) == 1 and name in row["items"][0]["name"], "approved scaled food drift")
            expected = (2,1120) if row["id"] == "ME001316" else (1,987)
            fail((row["items"][0]["quantity"],row["items"][0]["nutrition"]["energy_kcal"]["amount"]) == expected, "approved scale value drift")
        copied = deepcopy(row["items"])
        for item in copied:
            item["name"] = re.sub(r"^\[(?:시연|데모)\]\s*", "", item["name"])
            if item.get("cooking_session_id"):
                item["cooking_session_id"] = maps["cooking_sessions"][item["cooking_session_id"]]
            if factor != 1:
                item["quantity"] = amount(item["quantity"],factor)
                for line in item.get("ingredients",[]):
                    for field in ("allocated_quantity","consumed_quantity"):
                        if field in line: line[field] = amount(line[field],factor)
                for fact in item.get("nutrition",{}).values():
                    if fact["status"] == "calculated": fact["amount"] = amount(fact["amount"],factor)
                    else: fail(fact.get("amount") is None, "unknown nutrient contains amount")
        if old:
            fail(row["status"] == "confirmed" and copied and old["status"] in ("confirmed","draft"), "unsupported meal collision")
            fail(not row["feedback"] or row["feedback"] == old["feedback"], "feedback conflict")
            new["items"] = deepcopy(old["items"]) + copied
            new["status"] = "confirmed"
            new["revision"] = old["revision"] + 1
            fail(len(new["items"]) <= 20, "meal item capacity exceeded")
            if old["status"] == "draft": new["confirmed_at"] = row["confirmed_at"]
        else:
            new.update(id=meal_map[row["id"]],account_id=TARGET,member_id=MEMBERS[row["member_id"]],items=copied)
            if row.get("meal_session_id"): new["meal_session_id"] = maps["meal_sessions"][row["meal_session_id"]]
        if row.get("meal_session_id"):
            # Existing H1 group identities take priority and are shared by all copies.
            new["meal_session_id"] = maps["meal_sessions"][row["meal_session_id"]]
        new["save_request_key"] = request_map.get(row.get("save_request_key")) or nonce(namespace,"meal-save",row.get("save_request_key") or row["id"])
        new["payload_hash"] = digest({k:new[k] for k in ("member_id","meal_date","meal_slot","status","items","feedback")})
        (updates if old else inserts["meals"]).append(new)
    for row in source["external_meals"]:
        new = deepcopy(row)
        new.update(id=maps["external_meals"][row["id"]],account_id=TARGET)
        new["payload_hash"] = digest({k:v for k,v in new.items() if k != "payload_hash"})
        inserts["external_meals"].append(new)
    for row in source["external_meal_members"]:
        new = member_refs(row)
        new.update(account_id=TARGET,meal_id=maps["external_meals"][row["meal_id"]])
        if new.get("intake",{}).get("meal_record_id"):
            new["intake"]["meal_record_id"] = meal_map[new["intake"]["meal_record_id"]]
        inserts["external_meal_members"].append(new)
    native_blockers, missing_recipes = recipe_import_blockers(snapshot)
    return {"execution_gate":False,"state":"BLOCKED" if native_blockers else "NATIVE_REHEARSAL_REQUIRED", "namespace":namespace,
            "native_blockers":native_blockers,"missing_recipe_ids":missing_recipes,
            "source_hashes":{a:{t:digest(sorted(v[t],key=encoded)) for t in TABLES} for a,v in snapshot["tables"].items() if a in (SOURCE,TARGET)},
            "allocations":maps,"meal_map":meal_map,"inserts":inserts,"meal_updates":updates,
            "blockers":["native SQL constraints/RLS and exact source CAS rehearsal required",
                        "completed review replay/read links require native verification",
                        "external intake read must resolve approved scaled copied items",
                        "inventory/ledger/profile/photo preservation proof required",
                        "active cooking requires new H1 context and explicit confirmed review"]}


def quote(value):
    # Explicit escape strings are independent of standard_conforming_strings.
    return "E'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def review_sql(snapshot, proposal):
    """Concrete DML behind a default-false gate; caller must review all blockers."""
    fail(proposal["execution_gate"] is False, "builder never enables execution")
    sql = ["BEGIN ISOLATION LEVEL SERIALIZABLE;", "SET LOCAL lock_timeout='5s';",
           "CREATE TEMP TABLE transfer_execution_gate(allowed boolean) ON COMMIT DROP;",
           "INSERT INTO transfer_execution_gate VALUES(false);",
           "DO $gate$ BEGIN IF NOT (SELECT allowed FROM transfer_execution_gate) THEN RAISE EXCEPTION 'household_transfer_native_review_required'; END IF; END $gate$;"]
    native_blockers, missing = recipe_import_blockers(snapshot)
    if native_blockers:
        reason = "archived_recipe_copy_blocked" if missing else "recipe_availability_unverified"
        sql.append("DO $availability$ BEGIN RAISE EXCEPTION 'household_transfer_"+reason+"'; END $availability$;")
    sql.append("LOCK TABLE " + ",".join("kini_private."+t for t in TABLES) + " IN SHARE ROW EXCLUSIVE MODE;")
    for account in (SOURCE,TARGET):
        for table in TABLES:
            expected = sorted(snapshot["tables"][account][table],key=encoded)
            # Compare row multisets as JSONB, independent of Python/PG JSON whitespace.
            literal = quote(encoded(expected))
            tag = "$transfer_cas_" + digest(expected) + "$"
            while tag in literal:
                tag = tag[:-1] + "x$"
            sql.append("DO "+tag+" BEGIN IF EXISTS ((SELECT value FROM jsonb_array_elements("+literal+"::jsonb) EXCEPT ALL SELECT to_jsonb(t) FROM kini_private."+table+" t WHERE account_id="+quote(account)+") UNION ALL (SELECT to_jsonb(t) FROM kini_private."+table+" t WHERE account_id="+quote(account)+" EXCEPT ALL SELECT value FROM jsonb_array_elements("+literal+"::jsonb))) THEN RAISE EXCEPTION 'household_transfer_source_drift_"+table+"'; END IF; END "+tag+";")
    for table in ("recommendations","cooking_sessions","external_meals","meals","external_meal_members"):
        rows = proposal["inserts"][table]
        if not rows: continue
        columns = sorted(rows[0])
        fail(all(re.fullmatch(r"[a-z][a-z0-9_]*", name) for name in columns), "invalid SQL column name")
        fail(all(set(r)==set(columns) for r in rows), "inconsistent insert row shape")
        names = ",".join('"'+v+'"' for v in columns)
        sql.append("INSERT INTO kini_private."+table+"("+names+") SELECT "+names+" FROM jsonb_populate_recordset(NULL::kini_private."+table+","+quote(encoded(rows))+"::jsonb);")
    for row in proposal["meal_updates"]:
        fields = ("items","status","revision","confirmed_at","save_request_key","payload_hash","meal_session_id")
        sets = ",".join('"'+k+'"=v."'+k+'"' for k in fields)
        sql.append("UPDATE kini_private.meals t SET "+sets+" FROM jsonb_populate_record(NULL::kini_private.meals,"+quote(encoded(row))+"::jsonb) v WHERE t.account_id="+quote(TARGET)+" AND t.id=v.id;")
    sql.append("-- Operator must verify all preservation/replay/native blockers before enabling this proposal.\nCOMMIT;")
    return "\n".join(sql)


def allocation_sql(snapshot):
    """Run only within the root writer's transaction; sequence values never guessed."""
    parts = []
    for kind, identifiers in required_allocations(snapshot).items():
        prefix = PREFIXES[kind]
        allocator = "next_resource_id" if prefix in {"CS","CA"} else "next_short_id"
        for identifier in sorted(identifiers):
            parts.append("SELECT " + quote(kind) + " AS kind," + quote(identifier)
                         + " AS old_id,kini_private." + allocator + "(" + quote(prefix) + ") AS new_id")
    return " UNION ALL ".join(parts) + ";" if parts else "SELECT NULL::text kind,NULL::text old_id,NULL::text new_id WHERE false;"


def main():
    import argparse
    import gzip
    import os
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("allocations", type=Path)
    parser.add_argument("namespace")
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    data = args.snapshot.read_bytes()
    if args.snapshot.suffix == ".gz": data = gzip.decompress(data)
    snapshot = json.loads(data)
    proposal = build(snapshot, json.loads(args.allocations.read_text(encoding="utf-8")), args.namespace)
    args.output_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    for name, content in (("proposal.private.json",encoded(proposal)),
                          ("review.private.sql",review_sql(snapshot,proposal))):
        fd = os.open(args.output_dir / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd,"w",encoding="utf-8",newline="\n") as file:
            file.write(content)
    print(encoded({"execution_gate":False,"insert_counts":{k:len(v) for k,v in proposal["inserts"].items()},
                   "meal_update_count":len(proposal["meal_updates"]),"native_rehearsal_required":True}))


if __name__ == "__main__":
    main()
