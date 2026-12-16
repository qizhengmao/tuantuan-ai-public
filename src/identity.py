"""Resolve display names without using a nickname as a source identity."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from src.parse import message_time_sort_key


def _self_names(local_name: str) -> set[str]:
    return {str(local_name).strip().casefold(), "我", "me", "self"} - {""}


def is_self(message, local_name: str) -> bool:
    explicit = getattr(message, "is_self", None)
    if explicit is not None:
        return explicit
    return str(message.sender or "").strip().casefold() in _self_names(local_name)


def resolve_identities(messages: list, local_name: str) -> tuple[list, dict]:
    """Unify renamed IDs; qualify colliding names, including unidentified rows.

    Existing name-based clients remain compatible. Source IDs are preserved on
    every message and are also mapped to the unambiguous API selection key.
    """
    directories = {}
    for field in ("conversation", "sender"):
        names = {}
        latest = {}
        aliases = defaultdict(set)
        unresolved = set()
        for item in messages:
            if field == "sender" and is_self(item, local_name):
                continue
            identity = getattr(item, field + "_id", "")
            name = str(getattr(item, field, "") or "").strip()
            if identity:
                occurred = message_time_sort_key(item.time)
                if identity not in names or (name and occurred >= latest[identity]):
                    names[identity] = name or identity
                    latest[identity] = occurred
                if name:
                    aliases[name].add(identity)
            elif name:
                unresolved.add(name)
        current = defaultdict(set)
        for identity, name in names.items():
            current[name].add(identity)
        keys = {
            identity: f"{name} [{identity}]" if len(current[name]) > 1 or (
                name.casefold() in _self_names(local_name)
            ) else name
            for identity, name in names.items()
        }
        directories[field] = {"keys": keys, "aliases": dict(aliases), "names": names, "latest": latest,
                              "display_names": set(names.values()), "unresolved": unresolved}
    normalized = [resolve_message(item, directories, local_name) for item in messages]
    return normalized, directories


def resolve_message(message, directories: dict, local_name: str):
    values = {}
    for field in ("conversation", "sender"):
        name = str(getattr(message, field, "") or "").strip()
        identity = getattr(message, field + "_id", "")
        directory = directories[field]
        if field == "sender" and is_self(message, local_name):
            value = local_name
        elif identity:
            value = directory["keys"].get(identity, name or identity)
        else:
            candidates = directory["aliases"].get(name, set())
            value = directory["keys"][next(iter(candidates))] if len(candidates) == 1 else (
                f"{name} [身份未确认]" if len(candidates) > 1 else name
            )
            if field == "sender" and getattr(message, "is_self", None) is False and value.casefold() in _self_names(local_name):
                value = f"{name} [对方]"
        if value != getattr(message, field):
            values[field] = value
    return replace(message, **values) if values else message


def extend_identities(message, directories: dict, local_name: str) -> bool:
    """Add an unambiguous person in O(1), otherwise require rekeying history.

    Inspect both names before mutating either directory. Existing unknown
    rows must be resolved again when an alias first acquires a stable ID.
    """
    occurred = message_time_sort_key(message.time)
    changes = []
    for field in ("conversation", "sender"):
        if field == "sender" and is_self(message, local_name):
            continue
        identity = getattr(message, field + "_id", "")
        directory = directories[field]
        name = str(getattr(message, field, "") or "").strip()
        if identity:
            known = identity in directory["keys"]
            if not known and (name or identity) in directory["display_names"]:
                return False
            if name and name in directory["unresolved"] and identity not in directory["aliases"].get(name, ()):
                return False
            if known and name and name != directory["names"][identity] and occurred >= directory["latest"][identity]:
                return False
        changes.append((directory, identity, name))
    for directory, identity, name in changes:
        if not identity:
            if name:
                directory["unresolved"].add(name)
            continue
        if identity not in directory["keys"]:
            display = name or identity
            directory["keys"][identity] = (f"{display} [{identity}]"
                if display.casefold() in _self_names(local_name) else display)
            directory["names"][identity] = display
            directory["display_names"].add(display)
            directory["latest"][identity] = occurred
        if name:
            directory["aliases"].setdefault(name, set()).add(identity)
            directory["latest"][identity] = max(directory["latest"][identity], occurred)
    return True
