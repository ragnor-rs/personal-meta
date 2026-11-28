# Example Cast

**Every worked example in this repository uses the people below. None of them exists.**

The rules, schemas and scripts here teach through concrete cases, because several of them cannot be stated any other way: an ambiguous diminutive, a transliteration pair that name-matching misses, a participant/audience inversion, two records that describe one event and share almost no characters. A placeholder (`<PersonA>`) turns each of those into an assertion the reader has to take on trust.

So the examples are concrete and the people are invented. Use this cast when you write a new one — a fresh invented name is how a real one eventually gets in, because the next person assumes the unfamiliar name in the file beside theirs was also invented.

## The cast

| id | Name | Keys | Exists to demonstrate |
|----|------|------|----------------------|
| `p_0042` | Ngozi Okonkwo | `telegram_id: 700100001` | The canonical `people_involved` ref. One account, unambiguous. |
| `p_0007` | Marek Halvorsen | `telegram_id: 118273645` | A second ref, for milestones with more than one participant. |
| `p_0113` | Iryna Sobol | `telegram_id: 700200002`, alt `700200003` | **Two accounts, one person.** The case name-matching merges wrongly and `telegram_id` resolves. |
| `p_0150` | Нина Ковалёва | — | **Cyrillic↔Latin duplicate** with `p_0151`. |
| `p_0151` | Nina Kovaleva | — | The Latin stub of `p_0150`. A real merge that name-matching misses. |
| `p_0201` | Александр Ветров | variant `Саша` | **Ambiguous diminutive**, half one. |
| `p_0202` | Александр Тихонов | variant `Саша` | Ambiguous diminutive, half two. Two people really are both «Саша»; that is ordinary data, not a defect. |
| `p_0305` | Эмиль Журавский | — | **Declension**: Журавский → журавского. Stem matching, not whole-word. |
| `p_0306` | Глаша Линц | variants `Глафира`, `Глашей` | Declension and a diminutive↔full-name pair in one. |
| `p_0410` | Tomas Vrba | — | **The bystander.** Present in the chat a milestone was posted to, not at the event. |
| `p_0511` | Leopold Orlenko | — | A surname-only stub that would collide with `p_0512`. |
| `p_0512` | Leo Orlenko | — | Owns the surname `p_0511` would match on. The C6 loaded gun. |

Two first names appear twice on purpose — `Александр` and the `Mira` used in date-disambiguation examples — because distinct people sharing a first name is the condition several rules exist for.

## Organisations

`Northwind` and `Acme` for clients and projects, `example.com` / `example.net` for email, `+10000000000`-range numbers for phones. Never a real company, domain or number, including one that looks defunct.

## Two exceptions, both linguistic

`scripts/emotional_keywords.py` carries `Надежда` and `Горецкий` as **negative test cases**: the stem `надежд` matches the given name, and `горе` matches the surname. They are facts about Russian, which is why the stems `надежд` and `горе` are deliberately absent from the matcher. The same applies to `Саша` above. These are properties of the language, not references to anybody, and removing them would delete the evidence for a rule.
