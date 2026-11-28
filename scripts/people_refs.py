#!/usr/bin/env python3
"""One reader for `milestones[].people_involved`, in both shapes.

The field holds person references. Since the person-id migration each ref is:

    {"id": "p_0042", "name": "Ngozi Okonkwo"}

with the id AUTHORITATIVE and the name a denormalised display copy, kept because
history.json is read directly by a human. Before the migration a ref was a bare
name string, and milestones written by older tooling may still arrive that way,
so every reader accepts both.

Keeping that in one module is deliberate: the same enum was restated in three
command files once and drifted, which is what `enum_drift.py` exists to catch.
A ref shape is the same kind of thing.
"""


def ref_id(ref):
    """Person id, or None for a legacy bare-name ref."""
    return ref.get("id") if isinstance(ref, dict) else None


def ref_name(ref):
    """Display name in either shape. Never None for a well-formed ref."""
    return ref.get("name") if isinstance(ref, dict) else ref


def is_legacy(ref):
    return not isinstance(ref, dict)


def resolve(ref, by_id, by_name):
    """Return the people[] entry a ref points at, or None.

    Resolves by id first — that is the whole point of the id — and falls back to
    name only for legacy refs, matching the Identity Precedence order in
    docs/people-schema.md.
    """
    if isinstance(ref, dict):
        pid = ref.get("id")
        if pid is not None:
            return by_id.get(pid)
        return by_name.get(ref.get("name"))
    return by_name.get(ref)


def index(people):
    """(by_id, by_name) for a people[] list."""
    return ({p["id"]: p for p in people if p.get("id")},
            {p["name"]: p for p in people})


def make(person):
    """Build a ref from a people[] entry."""
    return {"id": person["id"], "name": person["name"]}
