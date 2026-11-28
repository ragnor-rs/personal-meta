#!/usr/bin/env python3
"""Flexible milestone-date parsing — single source of truth.

history.json dates come in six shapes: YYYY-MM-DD, YYYY-MM, YYYY, YYYY-QN,
YYYY-YYYY (a span), and any of those with a leading `~` (approximate). Every
copy of this ladder that lived inline in a command .md file drifted; this
module is the one implementation.

Branch order matches `.claude/skills/fix-structure/SKILL.md` -> Chronological Sort
Fix and gate E8 in `.claude/rules/quality-gates.md`: YYYY-YYYY, YYYY-QN,
YYYY-MM, YYYY-MM-DD, YYYY. The `~` is stripped first, so `~2014-03-02` parses
like `2014-03-02`.

Usage:
    from milestone_dates import parse_flex_date, sort_key
    data['milestones'].sort(key=lambda m: sort_key(m.get('date', '')))
"""

import re
from datetime import datetime

_SPAN = re.compile(r'^(\d{4})-(\d{4})$')
_QUARTER = re.compile(r'^(\d{4})-Q(\d)$')
_YEAR_MONTH = re.compile(r'^(\d{4})-(\d{2})$')
_FULL = re.compile(r'^(\d{4})-(\d{2})-(\d{2})$')
_YEAR = re.compile(r'^(\d{4})$')

UNPARSEABLE = (9999, 12, 31)


def sort_key(d):
    """Return a (year, month, day) tuple for any milestone date form.

    Unparseable / empty dates sort last via the (9999, 12, 31) sentinel, so this
    is safe to pass straight to list.sort(key=...).
    """
    if not d:
        return UNPARSEABLE
    d = d.lstrip('~')
    m = _SPAN.match(d)
    if m:
        return (int(m.group(1)), 1, 1)
    m = _QUARTER.match(d)
    if m:
        return (int(m.group(1)), (int(m.group(2)) - 1) * 3 + 1, 1)
    m = _YEAR_MONTH.match(d)
    if m:
        return (int(m.group(1)), int(m.group(2)), 1)
    m = _FULL.match(d)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _YEAR.match(d)
    if m:
        return (int(m.group(1)), 1, 1)
    return UNPARSEABLE


def parse_flex_date(d):
    """Return a datetime for any milestone date form, or None if unparseable.

    Imprecise forms resolve to their earliest instant: `2026-08` -> Aug 1,
    `2026` -> Jan 1, `2001-Q3` -> Jul 1, `2019-2021` -> Jan 1 2019.
    """
    key = sort_key(d)
    if key == UNPARSEABLE:
        return None
    try:
        return datetime(key[0], key[1], key[2])
    except ValueError:
        return None


if __name__ == '__main__':
    assert parse_flex_date('2026-08-23') == datetime(2026, 8, 23)
    assert parse_flex_date('2026-08') == datetime(2026, 8, 1)
    assert parse_flex_date('2026') == datetime(2026, 1, 1)
    assert parse_flex_date('~2014') == datetime(2014, 1, 1)
    assert parse_flex_date('2001-Q3') == datetime(2001, 7, 1)
    assert parse_flex_date('~2026-08-23') == datetime(2026, 8, 23)
    assert parse_flex_date('~2019-11') == datetime(2019, 11, 1)
    assert parse_flex_date('2019-2021') == datetime(2019, 1, 1)
    assert parse_flex_date('~2019-2021') == datetime(2019, 1, 1)
    assert parse_flex_date('~2001-Q3') == datetime(2001, 7, 1)
    assert parse_flex_date('') is None
    assert parse_flex_date(None) is None
    assert parse_flex_date('not a date') is None
    assert parse_flex_date('2026-13-01') is None      # month 13 is not a date
    assert (parse_flex_date('2026-08-24') - parse_flex_date('2026-08-23')).days == 1

    assert sort_key('~2014-03-02') == (2014, 3, 2)
    assert sort_key('2026-08-18') == (2026, 8, 18)
    assert sort_key('2026-08') == (2026, 8, 1)
    assert sort_key('2026') == (2026, 1, 1)
    assert sort_key('2001-Q3') == (2001, 7, 1)
    assert sort_key('2019-2021') == (2019, 1, 1)
    assert sort_key('') == UNPARSEABLE
    assert sort_key(None) == UNPARSEABLE
    assert sort_key('garbage') == UNPARSEABLE
    assert sort_key('2026-13-01') == (2026, 13, 1)    # sortable even if not a real date

    # every date shape present in profile/history.json must parse
    for shape in ('2026-08-18', '2026-08', '2026', '~2026', '2026-Q3',
                  '2019-2021', '~2026-08', '~2019-2021', '~2001-Q3', '~2026-08-18'):
        assert parse_flex_date(shape) is not None, shape

    print('OK')
