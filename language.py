"""The meeting language (review 2026-12-14-language-solo-prepare-bundle D1–D4, model chapter `language`).

A meeting is uk or en (``language`` in board.yaml, none means uk). It reaches new recordings, everything the agent
writes, and the customer-visible labels of the export, the confirmed-decisions page and the stage. The board's own
interface and the private panel stay Ukrainian: they render with the uk table.
"""

from __future__ import annotations

from meeting_types import DomainError

LANGUAGES = ("uk", "en")
DEFAULT = "uk"
LOCAL = ("127.0.0.1", "::1", "localhost")
NAMES = {"uk": "українська", "en": "English"}

LABELS = {
    "uk": {
        "contents": "Зміст", "state_at": "Стан на", "download": "⇩ Завантажити зауваження",
        "download_title": "Один файл з усіма зауваженнями для надсилання", "print": "Друк / PDF", "theme": "Тема",
        "general_remarks": "Загальні зауваження",
        "zoom_help": "Клік на діаграмі відкриває її на весь екран: W — по ширині, H — по висоті, P — повністю, "
                     "2/3 — збільшення, стрілки — гортання, Esc — закрити.",
        "col_n": "№", "col_variant": "Варіант", "col_kind": "Тип", "col_status": "Статус", "col_diagrams": "Діаграм",
        "col_questions": "Питань", "based_on": "На основі:", "changes": "Зміни відносно основи",
        "pros": "Переваги", "cons": "Недоліки / ризики", "questions": "Питання до обговорення", "sources": "Джерела",
        "remark_for": "Зауваження до варіанту",
        "remark_hint": "посилайтеся на питання за номером, напр.", "remark_placeholder": "Текст зауваження…",
        "general_placeholder": "Зауваження, що стосуються кількох варіантів або документа загалом…",
        "remarks_note": "Зауваження зберігаються в цьому браузері. Кнопка «Завантажити зауваження» формує один файл "
                        "з усіма зауваженнями для надсилання.",
        "remarks_heading": "Зауваження", "remarks_doc": "Документ «{title}», стан на {generated}.",
        "no_remarks": "Зауважень ще немає", "remarks_file": "зауваження",
        "empty": "Поки порожньо.", "evidence": "підстава:",
        "c4_title": "Рівень C4 і система", "fit": "Вмістити (P)", "by_width": "По ширині (W)",
        "by_height": "По висоті (H)", "height": "висота", "whole": "весь", "fullscreen": "⤢ На весь екран",
        "close": "✕ Закрити (Esc)", "not_drawn": "Не вдалося намалювати:", "drawing": "малюється…",
        "proposal": "пропозиція", "agreed": "погоджено", "speaker": "рішення автора", "recorded": "Зафіксовано:",
        "confirmed_title": "погоджені рішення", "confirmed_heading": "Погоджені рішення",
        "decisions": "Рішення", "no_confirmed": "Погоджених рішень немає.", "action_items": "Доручення",
        "until": "до", "not_agreed": "Ще не погоджено:",
        "bundle_readme": "Вихідні тексти діаграм експортованих варіантів (index.html показує їх намальованими).",
        "bundle_tools": "Кожен формат малює свій інструмент:",
    },
    "en": {
        "contents": "Contents", "state_at": "As of", "download": "⇩ Download remarks",
        "download_title": "One file with all remarks, to send back", "print": "Print / PDF", "theme": "Theme",
        "general_remarks": "General remarks",
        "zoom_help": "Click a diagram to open it full screen: W — fit width, H — fit height, P — whole, "
                     "2/3 — zoom, arrows — next and previous, Esc — close.",
        "col_n": "No.", "col_variant": "Variant", "col_kind": "Kind", "col_status": "Status",
        "col_diagrams": "Diagrams", "col_questions": "Questions", "based_on": "Based on:",
        "changes": "Changes from the base", "pros": "Pros", "cons": "Cons / risks",
        "questions": "Questions for discussion", "sources": "Sources", "remark_for": "Remarks on variant",
        "remark_hint": "refer to questions by number, e.g.", "remark_placeholder": "Your remark…",
        "general_placeholder": "Remarks on several variants or on the document as a whole…",
        "remarks_note": "Remarks are kept in this browser. «Download remarks» makes one file with all of them to "
                        "send back.",
        "remarks_heading": "Remarks", "remarks_doc": "Document «{title}», as of {generated}.",
        "no_remarks": "No remarks yet", "remarks_file": "remarks",
        "empty": "Nothing yet.", "evidence": "evidence:",
        "c4_title": "C4 level and system", "fit": "Fit (P)", "by_width": "Width (W)", "by_height": "Height (H)",
        "height": "height", "whole": "whole", "fullscreen": "⤢ Full screen", "close": "✕ Close (Esc)",
        "not_drawn": "Could not draw:", "drawing": "drawing…",
        "proposal": "proposal", "agreed": "agreed", "speaker": "author's decision", "recorded": "Recorded:",
        "confirmed_title": "confirmed decisions", "confirmed_heading": "Confirmed decisions",
        "decisions": "Decisions", "no_confirmed": "No confirmed decisions.", "action_items": "Action items",
        "until": "by", "not_agreed": "Not agreed yet:",
        "bundle_readme": "Diagram sources of the exported variants (index.html shows them rendered).",
        "bundle_tools": "Each format is rendered by its own tool:",
    },
}

KINDS = {"uk": {"as-is": "AS-IS", "to-be": "TO-BE (ТЗ)", "proposal": "Пропозиція", "alternative": "Альтернатива"},
         "en": {"as-is": "AS-IS", "to-be": "TO-BE (requirements)", "proposal": "Proposal",
                "alternative": "Alternative"}}
STATUSES = {"uk": {"draft": "чернетка", "discussed": "обговорено", "preferred": "обрано", "rejected": "відхилено"},
            "en": {"draft": "draft", "discussed": "discussed", "preferred": "preferred", "rejected": "rejected"}}
FIELDS = {"uk": {"owner": "відповідальний", "due": "строк", "person": "учасник", "done": "зроблено", "next": "далі",
                 "blockers": "блокери", "ticket": "тікет", "said": "сказано", "tracker_state": "у трекері",
                 "title": "назва", "description": "опис", "links": "пов’язано", "screen": "екран", "kind": "вид"},
          "en": {"owner": "owner", "due": "due", "person": "person", "done": "done", "next": "next",
                 "blockers": "blockers", "ticket": "ticket", "said": "said", "tracker_state": "in the tracker",
                 "title": "title", "description": "description", "links": "links", "screen": "screen",
                 "kind": "kind"}}
SECTION_TITLES_EN = {
    "variants": "Variants", "agenda": "Agenda", "decisions": "Decisions", "action-items": "Action items",
    "risks": "Risks", "open-questions": "Open questions", "people": "People", "blockers": "Blockers",
    "tickets": "Tickets", "acceptance-criteria": "Acceptance criteria", "gaps": "Gaps",
    "code-constraints": "Code constraints", "proposed-tickets": "Proposed tickets", "remarks": "Remarks",
    "accepted": "Accepted", "defects": "Defects", "scope": "Scope", "assumptions": "Assumptions",
    "out-of-scope": "Out of scope", "timeline": "Timeline", "impact": "Impact", "causes": "Causes",
    "actions": "Actions"}

# what a message in the call's chat starts with (review 2026-12-22-meet-chat D3)
MEET = {
    "uk": {"advice": {"suggestion": "Пропозиція", "risk": "Ризик", "question": "Питання", "argument": "Аргумент",
                      "answer": "Відповідь", "gap": "Розбіжність"},
           "decision": "Рішення", "proposal": "Пропозиція рішення", "action": "Доручення", "until": "до",
           "assistant": "[асистент]", "screen": "Екран",
           "auto": {"question": "питання", "suggestion": "пропозиції", "risk": "ризики", "argument": "аргументи",
                    "answer": "відповіді", "gap": "розбіжності", "agreed-decision": "погоджені рішення",
                    "action-item": "доручення"}},
    "en": {"advice": {"suggestion": "Suggestion", "risk": "Risk", "question": "Question", "argument": "Argument",
                      "answer": "Answer", "gap": "Gap"},
           "decision": "Decision", "proposal": "Proposed decision", "action": "Action item", "until": "by",
           "assistant": "[assistant]", "screen": "Screen"}}


def language_of(board: dict | None) -> str:
    lang = (board or {}).get("language")
    return lang if lang in LANGUAGES else DEFAULT


def labels(lang: str) -> dict:
    """The table a customer-visible page renders with: labels, kinds, statuses and item fields."""
    lang = lang if lang in LANGUAGES else DEFAULT
    return {**LABELS[lang], "kinds": KINDS[lang], "statuses": STATUSES[lang], "fields": FIELDS[lang], "lang": lang}


def item_label(item: dict, lang: str) -> str | None:
    """«пропозиція» / «погоджено HH:MM» / «рішення автора» in the meeting's language (label_key from the board)."""
    key = item.get("label_key")
    if not key:
        return item.get("label")
    t = LABELS[lang if lang in LANGUAGES else DEFAULT]
    return f"{t['agreed']} {item.get('agreed_at') or ''}".strip() if key == "agreed" else t[key]


def relabel(sections: list[dict], lang: str) -> list[dict]:
    """Section titles and item labels for a customer-visible page; the board itself stays uk."""
    if lang == DEFAULT:
        return sections
    return [{**s, "title": SECTION_TITLES_EN.get(s["id"], s["title"]),
             "items": [{**i, "label": item_label(i, lang)} if i.get("label_key") else i for i in s["items"]]}
            for s in sections]


# --- choose-meeting-language -----------------------------------------------------------------------------------------

def decide_choose(state: dict, command: dict) -> list[dict]:
    """state: language in force; command: language, client."""
    if command.get("client") and command["client"] not in LOCAL:
        raise DomainError("forbidden", "the language is chosen only from this computer")
    lang = command.get("language")
    if lang not in LANGUAGES:
        raise DomainError("invalid", "language must be uk or en")
    if lang == state.get("language", DEFAULT) and state.get("set"):
        return []
    return [{"type": "meeting/language-chosen", "language": lang}]


def prompt_line(lang: str) -> str | None:
    """What the agent is told about the language (write-in-language); a Ukrainian meeting's prompt is unchanged."""
    if lang == DEFAULT:
        return None
    return (f"Meeting language: {lang} — write diagram labels, variant texts, section items, advice and your one-line "
            f"answer in {'English' if lang == 'en' else lang}")
