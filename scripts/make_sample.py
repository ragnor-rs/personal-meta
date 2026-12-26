#!/usr/bin/env python3
"""Generate a synthetic profile that the gates can run against.

A fresh clone has no corpus, so every gate reports a missing file and nothing
demonstrates that the engine works. This writes a small, entirely invented
profile using the cast in `docs/example-cast.md` — enough milestones and people
to exercise cross-references, identity keys, emotional content, chronology and
every enum.

**It is a generator, not a committed fixture.** `*.json` is gitignored at any
depth on purpose: the profile, the writer job files and the agent metadata are
all JSON, and a committed sample is one careless `git add -f` away from
teaching the next person that JSON in this tree is sometimes fine. Code is
auditable in a way a blob of data is not — nothing real can hide in a file
whose every value is written out in the source.

    python3 scripts/make_sample.py                  # -> the configured profile_dir
    python3 scripts/make_sample.py --out /tmp/demo  # -> anywhere
    python3 scripts/make_sample.py --force          # overwrite a non-empty target

Then:

    python3 scripts/extract_gates.py --year 2019
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

# The cast, from docs/example-cast.md. Identity keys are invented and the email
# domains are the RFC 2606 reserved ones, so none can collide with a real
# account however the file is reused.
PEOPLE = [
    {
        "id": "p_0042", "name": "Ngozi Okonkwo", "dunbar_layer": "support_5",
        "name_variants": ["Ngozi", "Нгози"],
        "context": "Co-founder of the Northwind engagement; the canonical people_involved ref",
        "first_contact": "2013-07-10", "last_contact": "2019-11-02", "frequency": 412,
        "telegram_id": 700100001, "telegram": "ngozi_o",
        "emails": ["ngozi.o@example.com"], "phones": ["+16505550142"],
        "sources": ["telegram", "emails"], "shared_events": [], "notes": "",
    },
    {
        "id": "p_0007", "name": "Marek Halvorsen", "dunbar_layer": "sympathy_15",
        "name_variants": ["Marek"],
        "context": "Second participant on multi-person milestones",
        "first_contact": "2016-02-14", "last_contact": "2019-09-20", "frequency": 188,
        "telegram_id": 118273645, "emails": ["marek@example.net"], "phones": [],
        "sources": ["telegram"], "shared_events": [], "notes": "",
    },
    {
        "id": "p_0113", "name": "Iryna Sobol", "dunbar_layer": "sympathy_15",
        "name_variants": ["Iryna", "Ira"],
        "context": "Two Telegram accounts, one person — the case name-matching merges wrongly",
        "first_contact": "2015-05-03", "last_contact": "2019-12-18", "frequency": 97,
        "telegram_id": 700200002, "emails": [], "phones": [],
        "sources": ["telegram"], "shared_events": [],
        "notes": "Alternate account telegram_id=700200003 — resolve on the key, never the name",
    },
    {
        "id": "p_0201", "name": "Александр Ветров", "dunbar_layer": "affinity_50",
        "name_variants": ["Саша", "Ветров"],
        "context": "Ambiguous diminutive, half one — «Саша» is claimed by two entries, which is ordinary data",
        "first_contact": "2017-03-11", "last_contact": "2019-07-04", "frequency": 54,
        "telegram_id": 410228364, "emails": [], "phones": [],
        "sources": ["telegram"], "shared_events": [], "notes": "",
    },
    {
        "id": "p_0202", "name": "Александр Тихонов", "dunbar_layer": "active_150",
        "name_variants": ["Саша", "Тихонов"],
        "context": "Ambiguous diminutive, half two",
        "first_contact": "2018-01-09", "last_contact": "2019-05-30", "frequency": 23,
        "telegram_id": 410559102, "emails": [], "phones": [],
        "sources": ["telegram"], "shared_events": [], "notes": "",
    },
    {
        "id": "p_0306", "name": "Глаша Линц", "dunbar_layer": "support_5",
        "name_variants": ["Глафира", "Глашей", "Глашу"],
        "context": "Declining given name — stem matching, never whole words",
        "first_contact": "2014-08-22", "last_contact": "2019-12-28", "frequency": 605,
        "telegram_id": 338901277, "emails": [], "phones": [],
        "sources": ["telegram", "whatsapp"], "shared_events": [], "notes": "",
    },
    {
        "id": "p_0410", "name": "Tomas Vrba", "dunbar_layer": "active_150",
        "name_variants": ["Tom"],
        "context": "The bystander — in the chat a milestone was posted to, not at the event",
        "first_contact": "2016-11-30", "last_contact": "2019-10-15", "frequency": 141,
        "telegram_id": 204418899, "emails": [], "phones": [],
        "sources": ["telegram"], "shared_events": [], "notes": "",
    },
]

# Twelve milestones: above EMOTIONAL_MIN_N so gate E10 scores rather than SKIPs,
# chronological, every category and verification level represented, ids unique.
# `people_involved` is filled from REFS below so both directions always agree.
MILESTONES = [
    ("2019-01-14_moved_into_the_riverside_flat", "2019-01-14",
     "Moved into the Riverside flat", "relocation",
     "First place of their own; ended a year of sublets.", "emails", "HIGH",
     "\"Keys are with the agent from Monday the 14th — the flat is yours.\" (emails.db:rowid=1001)",
     ["p_0042"]),
    ("2019-02-02_started_at_northwind", "2019-02-02",
     "Started at Northwind as a backend engineer", "career",
     "Ended four months of searching; proud and nervous in equal measure.", "emails", "HIGH",
     "\"Welcome to the team! Your start date is February 2nd.\" (emails.db:rowid=1012)",
     ["p_0042", "p_0007"]),
    ("2019-02-19_resumed_evening_classes", "2019-02-19",
     "Resumed evening Portuguese classes after a two-year gap", "education",
     "Picked up a thread abandoned in 2017.", "telegram", "MEDIUM",
     "\"Записался обратно на вечерние, начинаю во вторник\" (telegram.db:rowid=20431)",
     ["p_0306"]),
    ("2019-03-21_diagnosed_with_a_vitamin_d_deficiency", "2019-03-21",
     "Diagnosed with a vitamin D deficiency", "health",
     "Explained the winter exhaustion that had read as burnout.", "emails", "MEDIUM",
     "\"Your results show a marked deficiency — starting supplementation now.\" (emails.db:rowid=1104)",
     []),
    ("2019-04-07_argument_with_marek_over_the_project_split", "2019-04-07",
     "Argument with Marek Halvorsen over the project split", "relationship",
     "First real conflict with a close colleague; left them both resentful for a fortnight.", "telegram", "HIGH",
     "\"злюсь: ты выбрал всё сам, не посоветовавшись\" (telegram.db:rowid=21877)",
     ["p_0007"]),
    ("2019-05-30_father_s_sixtieth_birthday_dinner", "2019-05-30",
     "Father's sixtieth birthday dinner", "family",
     "Whole family in one room for the first time since 2016.", "whatsapp", "MEDIUM",
     "\"Глафира подтвердила ресторан на субботу — шестидесятилетие отца отмечаем там\" (whatsapp.db:chat=Family)",
     ["p_0306"]),
    ("2019-06-18_two_week_trip_along_the_coast", "2019-06-18",
     "Two-week trip along the coast", "travel",
     "First holiday taken without a laptop.", "telegram", "HIGH",
     "\"выехали! первый отпуск за три года без ноута\" (telegram.db:rowid=23012)",
     ["p_0306", "p_0113"]),
    ("2019-07-04_joined_the_thursday_climbing_group", "2019-07-04",
     "Joined the Thursday climbing group", "recreation",
     "Became the main standing social commitment of the year.", "telegram", "MEDIUM",
     "\"Ветров закрепил за тобой место в четверговой группе — снаряжение общее\" (telegram.db:chat=Thursday climbing)",
     ["p_0201"]),
    ("2019-08-15_cleared_the_last_of_the_student_debt", "2019-08-15",
     "Cleared the last of the student debt", "finances",
     "Relief out of proportion to the sum; it had been running since 2011.", "emails", "HIGH",
     "\"Final payment received. Your loan balance is now zero.\" (emails.db:rowid=1388)",
     []),
    ("2019-09-20_published_the_first_long_essay", "2019-09-20",
     "Published the first long essay", "personal",
     "Wrote in public for the first time; the reaction was better than feared.", "notes", "LOW",
     "\"Finally hit publish. Terrified, then oddly fine.\" (notes.db:rowid=771)",
     ["p_0007"]),
    ("2019-10-15_currency_controls_tightened", "2019-10-15",
     "Currency controls tightened on outbound transfers", "context",
     "Background condition that shaped the following year's banking decisions.", "web-search",
     "UNVERIFIED",
     "Context entry, no verbatim source quote. VERIFIED: contemporary reporting (searched EN + RU)",
     []),
    ("2019-12-28_year_end_review_with_glasha", "2019-12-28",
     "Year-end review with Глаша Линц", "relationship",
     "Ended the year with a shared plan for the next one; hopeful about it.", "telegram", "HIGH",
     "\"составили список на январь, теплица идёт первым пунктом\" (telegram.db:rowid=26554)",
     ["p_0306", "p_0042"]),
]

QUARTERLY_CONTEXT = {
    "2019-Q1": "Moved flat and started at Northwind. Winter exhaustion later explained by a deficiency.",
    "2019-Q2": "First serious conflict with a close colleague; family gathering at the end of May.",
    "2019-Q3": "The most social quarter of the year — a holiday, a standing climbing group, debt cleared.",
    "2019-Q4": "Quieter. First public writing, and a year-end conversation that set the plan for the next one.",
}


def build() -> tuple[dict, dict, dict, dict]:
    milestones, back = [], {p["id"]: [] for p in PEOPLE}
    by_id = {p["id"]: p for p in PEOPLE}
    for mid, date, event, cat, impact, source, vl, stext, refs in MILESTONES:
        assert len(stext) <= 300, f"{mid}: source_text over the 300-char cap"
        milestones.append({
            "id": mid, "date": date, "event": event, "category": cat,
            "impact": impact, "source": source,
            "source_text": stext, "verification_level": vl,
            "people_involved": [{"id": r, "name": by_id[r]["name"]} for r in refs],
        })
        for r in refs:
            back[r].append(mid)

    people = []
    for p in PEOPLE:
        q = dict(p)
        q["shared_events"] = back[p["id"]]          # reciprocity, by construction
        q.setdefault("peak_layer", None)
        q.setdefault("why_reconnect", None)
        q.setdefault("reconnection_status", None)
        people.append(q)

    history = {
        "milestones": milestones, "quarterly_context": QUARTERLY_CONTEXT,
        "folded_milestones": [], "lifetime_periods": [],
    }
    active = {
        "goals": [], "blockers": [],
        "initialization": {"status": "complete", "last_completed": "2019-Q4",
                           "next_chunk": None, "skipped_items": []},
    }
    # Empty, but of the type each schema declares: a mapping stub written as a
    # list is a WRONG_TYPE violation, so a sample built that way fails the
    # structure gates it exists to exercise.
    stable = {
        "personal": {},
        "identity": {"big_five": {}, "traits": [], "values_ranked": []},
        "ikigai": {"love": [], "good_at": [], "needed": [], "paid_for": []},
        "interests": {"hobbies": [], "hobbies_dormant": [], "hobbies_planned": [],
                      "fandoms": [], "patterns": {}, "likes": [], "dislikes": []},
        "life_chapters": [], "company_profiles": {}, "online_profiles": {},
        "published_works": [],
    }
    return history, dict(people=people), active, stable


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=paths.PROFILE_DIR)
    ap.add_argument("--force", action="store_true",
                    help="overwrite existing files in the target directory")
    a = ap.parse_args()

    history, people, active, stable = build()
    files = {"history.json": history, "people.json": people,
             "active.json": active, "stable.json": stable}

    existing = [n for n in files if (a.out / n).exists()]
    if existing and not a.force:
        raise SystemExit(
            f"refusing to overwrite {', '.join(existing)} in {a.out} — pass --force.\n"
            f"If that is a real profile, point --out somewhere else instead.")

    a.out.mkdir(parents=True, exist_ok=True)
    for name, payload in files.items():
        (a.out / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(files)} files to {a.out}: "
          f"{len(history['milestones'])} milestones, {len(people['people'])} people")
    print("next:  python3 scripts/extract_gates.py --year 2019"
          + (f" --history {a.out}/history.json --people {a.out}/people.json "
             f"--active {a.out}/active.json" if a.out != paths.PROFILE_DIR else ""))
    # The cast is built to trip detections, not to score clean — two people really
    # are both «Саша», and a surname-only stub really does shadow another entry.
    # Saying so here keeps the expected FAIL from reading as a broken sample.
    print("       E20 FAILs on purpose: the cast carries the ambiguous-variant and\n"
          "       surname-collision pairs those gates exist to catch. See\n"
          "       docs/example-cast.md. E21-E23 SKIP — they need the source DBs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
