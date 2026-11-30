"""
Remote MCP server with Streamable HTTP transport.

Exposes read-only database tools for courses, catalogue changes, study plans,
and specializations at the /mcp endpoint on the FastAPI application.
All tools use the existing SQLAlchemy session factory and always
require an academic_year parameter.

Built with the official MCP Python SDK (mcp >= 1.0.0).
Stateless — suitable for serverless deployments.
"""

from __future__ import annotations

import asyncio
import difflib
import hmac
import json
import logging
import re
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

from mcp.server import Server
from mcp.server.request_state import ServerRequestContext
from mcp.server.streamable_http import TransportSecuritySettings
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    Tool,
)
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

_YEAR_INPUT_PATTERN = re.compile(r"^(\d{2}|\d{4})\s*[-/\u2013\u2014]\s*(\d{2}|\d{4})$")

# Common spellings that models send instead of the canonical values. Anything
# not listed here is passed through unchanged and rejected by normal validation.
_LANGUAGE_ALIASES = {
    "da": "da", "da-dk": "da", "dansk": "da", "danish": "da",
    "en": "en", "en-gb": "en", "en-us": "en", "engelsk": "en", "english": "en",
}
_TEACHING_LANGUAGE_ALIASES = {
    "english": "English", "engelsk": "English", "en": "English",
    "danish": "Danish", "dansk": "Danish", "da": "Danish",
}
_LEVEL_ALIASES = {
    "bsc": "BSc", "bachelor": "BSc",
    "msc": "MSc", "master": "MSc", "kandidat": "MSc",
    "phd": "PhD", "ph.d.": "PhD", "ph.d": "PhD",
}
_DEGREE_TYPE_ALIASES = {
    "bachelor": "Bachelor", "bsc": "Bachelor",
    "master": "Master", "msc": "Master", "kandidat": "Master",
}

# Optional course fields that list-returning tools can add on request, so the
# client does not need a follow-up get_courses call (each call costs credits).
_INCLUDE_FIELDS: tuple[str, ...] = (
    "prerequisites",
    "mandatory_prerequisites",
    "exam",
    "evaluation",
    "learning_objectives",
    "content",
)
_LOCALIZED_INCLUDE_FIELDS = frozenset(
    {"prerequisites", "mandatory_prerequisites", "learning_objectives", "content"}
)

_INCLUDE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "description": (
        "Extra course fields to return in this same call. Use it when the question concerns "
        "prerequisites, exam, evaluation, learning objectives or content, instead of calling "
        "get_courses afterwards."
    ),
    "items": {"type": "string", "enum": list(_INCLUDE_FIELDS)},
    "uniqueItems": True,
}

_INCLUDE_LANGUAGE_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": "Language for include fields; use 'da' for Danish and 'en' for English",
    "enum": ["da", "en"],
}

# ---------------------------------------------------------------------------
# Tool schemas (MCP inputSchema)
# ---------------------------------------------------------------------------

_GET_COURSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "course_number": {
            "type": "string",
            "description": "The 5-digit course number (e.g. '02150')",
            "pattern": "^[0-9]{5}$",
        },
        "academic_year": {
            "type": "string",
            "description": "Academic year filter (e.g. '2026-2027')",
            "pattern": "^[0-9]{4}-[0-9]{4}$",
        },
        "response_language": {
            "type": "string",
            "description": "Preferred response language; use 'da' for Danish and 'en' for English",
            "enum": ["da", "en"],
        },
    },
    "required": ["course_number", "academic_year"],
}

_GET_COURSES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "course_numbers": {
            "type": "array",
            "description": (
                "Known 5-digit course numbers (up to 50) to retrieve together. Use this when "
                "several specific courses need to be compared or classified."
            ),
            "items": {"type": "string", "pattern": "^[0-9]{5}$"},
            "minItems": 1,
            "maxItems": 50,
        },
        "academic_year": {
            "type": "string",
            "description": "Academic year filter (e.g. '2026-2027')",
            "pattern": "^[0-9]{4}-[0-9]{4}$",
        },
        "response_language": {
            "type": "string",
            "description": "Preferred response language; use 'da' for Danish and 'en' for English",
            "enum": ["da", "en"],
        },
    },
    "required": ["course_numbers", "academic_year"],
}

_SEARCH_COURSES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "q": {
            "type": "string",
            "description": "Search keyword or phrase",
        },
        "academic_year": {
            "type": "string",
            "description": "Academic year filter (e.g. '2026-2027')",
            "pattern": "^[0-9]{4}-[0-9]{4}$",
        },
        "search_language": {
            "type": "string",
            "description": "Language for returned titles and descriptions; use 'da' or 'en'",
            "enum": ["da", "en"],
        },
        "level": {
            "type": "string",
            "description": "Course level filter (e.g. 'BSc', 'MSc', 'PhD')",
        },
        "ects": {
            "type": "number",
            "description": "Filter by ECTS credits (e.g. 5, 7.5, 10)",
            "exclusiveMinimum": 0,
            "maximum": 120,
        },
        "limit": {
            "type": "integer",
            "description": (
                "Maximum number of results to return: up to 20 in summary mode (default 10) "
                "and up to 100 per page in all mode (default 100)."
            ),
            "minimum": 1,
            "maximum": 100,
        },
        "offset": {
            "type": "integer",
            "description": (
                "Pagination offset for all mode; follow next_offset to retrieve more results"
            ),
            "minimum": 0,
        },
        "result_mode": {
            "type": "string",
            "description": (
                "Use summary for a bounded selection of the best matches. Use all only when "
                "the user explicitly asks for every match, then follow next_offset until null."
            ),
            "enum": ["summary", "all"],
            "default": "summary",
        },
        "period": {
            "type": "string",
            "description": "Teaching period filter (e.g. E or F)",
        },
        "department": {
            "type": "string",
            "description": (
                "Department name or distinctive part of it (e.g. 'DTU Compute' or 'Compute')"
            ),
            "minLength": 1,
            "maxLength": 200,
        },
        "language": {
            "type": "string",
            "description": "Teaching language filter, distinct from search_language",
            "enum": ["English", "Danish"],
        },
        "include": _INCLUDE_SCHEMA,
    },
    "required": ["q", "academic_year", "search_language"],
}

_GET_NEW_COURSES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "academic_year": {
            "type": "string",
            "description": "The newer academic year to inspect (e.g. '2026-2027')",
            "pattern": "^[0-9]{4}-[0-9]{4}$",
        },
        "previous_academic_year": {
            "type": "string",
            "description": "Optional comparison year; defaults to the immediately preceding academic year",
            "pattern": "^[0-9]{4}-[0-9]{4}$",
        },
        "response_language": {
            "type": "string",
            "description": "Language for returned titles; use 'da' or 'en'",
            "enum": ["da", "en"],
        },
        "level": {
            "type": "string",
            "description": "Optional course level filter",
            "enum": ["BSc", "MSc", "PhD"],
        },
        "q": {
            "type": "string",
            "description": "Optional subject keyword or phrase, preferably canonical English",
        },
        "ects": {
            "type": "number",
            "description": "Optional exact ECTS filter (e.g. 5, 7.5, 10)",
            "exclusiveMinimum": 0,
            "maximum": 120,
        },
        "limit": {
            "type": "integer",
            "description": "Maximum number of course entries to return (max 200)",
            "minimum": 1,
            "maximum": 200,
        },
        "include": _INCLUDE_SCHEMA,
    },
    "required": ["academic_year", "response_language"],
}

_GET_STUDY_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "program_name": {
            "type": "string",
            "description": "Name of the study program (e.g. 'Software Technology')",
        },
        "academic_year": {
            "type": "string",
            "description": "Academic year filter (e.g. '2026-2027')",
            "pattern": "^[0-9]{4}-[0-9]{4}$",
        },
        "degree_type": {
            "type": "string",
            "description": "Optional degree type, normally Bachelor or Master",
            "enum": ["Bachelor", "Master"],
        },
        "include": _INCLUDE_SCHEMA,
        "response_language": _INCLUDE_LANGUAGE_SCHEMA,
    },
    "required": ["program_name", "academic_year"],
}

_GET_SPECIALIZATIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "program_name": {
            "type": "string",
            "description": "Name of the MSc study program (e.g. 'Computer Science and Engineering')",
        },
        "specialization_name": {
            "type": "string",
            "description": "Optional specialization name; omit it to list every specialization for the program",
        },
        "academic_year": {
            "type": "string",
            "description": "Academic year used to select the imported study program (e.g. '2026-2027')",
            "pattern": "^[0-9]{4}-[0-9]{4}$",
        },
        "include": _INCLUDE_SCHEMA,
        "response_language": _INCLUDE_LANGUAGE_SCHEMA,
    },
    "required": ["program_name", "academic_year"],
}

# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

_COURSE_TOOL = Tool(
    name="get_course",
    description=(
        "Get details for a single DTU course by its 5-digit course number. "
        "Returns course information including title, ECTS, level, description, "
        "prerequisites, and more."
    ),
    inputSchema=_GET_COURSE_SCHEMA,
)

_COURSES_TOOL = Tool(
    name="get_courses",
    description=(
        "Get full official details for up to 50 known DTU course numbers in one request. "
        "Useful when comparing or classifying a previously identified set of courses. "
        "Returns localized course details and reports numbers not found in the selected year. "
        "Do not call it for details that another tool already returned in this conversation."
    ),
    inputSchema=_GET_COURSES_SCHEMA,
)

_SEARCH_COURSES_TOOL = Tool(
    name="search_courses",
    description=(
        "Search for DTU courses by keyword and optional filters. "
        "Searches both Danish and English course text, merges duplicate courses, and uses "
        "search_language only to select the language of returned titles and descriptions. "
        "Use department when the user restricts the search to a named DTU department. "
        "Use result_mode=summary for an ordinary bounded recommendation and result_mode=all "
        "only for an explicitly complete, paginated result (up to 100 courses per page). "
        "Returns the selected matching courses in ascending course-number order, with "
        "localized titles and descriptions. Use include to add prerequisites, exam, evaluation, "
        "learning objectives or content for every returned course in the same call."
    ),
    inputSchema=_SEARCH_COURSES_SCHEMA,
)

_GET_NEW_COURSES_TOOL = Tool(
    name="get_new_courses",
    description=(
        "Compare two imported DTU course catalogues and list courses whose number is absent "
        "from the previous year. Uses DTU PreviousCourse metadata to distinguish courses that "
        "received a new number from courses that were newly created. Can filter the result by "
        "subject keyword, exact ECTS credits, and course level. Use include to add details such "
        "as exam or prerequisites for each listed course in the same call."
    ),
    inputSchema=_GET_NEW_COURSES_SCHEMA,
)

_GET_STUDY_PLAN_TOOL = Tool(
    name="get_study_plan",
    description=(
        "Get the full study plan for a DTU study program. "
        "Returns sections, requirements, courses, and ECTS breakdown. Use include to add "
        "details such as prerequisites or exam for the plan's courses in the same call; they "
        "are returned once per course number in course_details."
    ),
    inputSchema=_GET_STUDY_PLAN_SCHEMA,
)

_GET_SPECIALIZATIONS_TOOL = Tool(
    name="get_specializations",
    description=(
        "List optional official DTU specialization paths for an MSc program, or get the structured course "
        "requirements for one named specialization. A specialization's requirements are not automatically "
        "mandatory for every student in the programme. Distinguishes mandatory, choice, recommended, and "
        "historical courses. Use include to add details such as prerequisites or exam for the listed "
        "courses in the same call; they are returned once per course number in course_details."
    ),
    inputSchema=_GET_SPECIALIZATIONS_SCHEMA,
)

ALL_TOOLS: list[Tool] = [
    _COURSE_TOOL,
    _COURSES_TOOL,
    _SEARCH_COURSES_TOOL,
    _GET_NEW_COURSES_TOOL,
    _GET_STUDY_PLAN_TOOL,
    _GET_SPECIALIZATIONS_TOOL,
]

# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------


def _normalize_academic_year(value: Any) -> str | None:
    """Return YYYY-YYYY for spellings such as 2026-2027, 2026/2027, 2026-27 or 26/27."""
    if not isinstance(value, str):
        return None
    match = _YEAR_INPUT_PATTERN.fullmatch(value.strip())
    if not match:
        return None
    first, second = match.groups()
    start = int(first) if len(first) == 4 else 2000 + int(first)
    if len(second) == 4:
        end = int(second)
    else:
        end = start - start % 100 + int(second)
        if end < start:
            end += 100
    if end != start + 1:
        return None
    return f"{start}-{end}"


def _academic_year(arguments: dict[str, Any]) -> str | None:
    return _normalize_academic_year(arguments.get("academic_year"))


def _normalize_choice(value: Any, aliases: dict[str, str]) -> Any:
    """Map known spellings to the canonical value; leave anything else for validation."""
    if isinstance(value, str):
        return aliases.get(value.strip().casefold(), value)
    return value


def _parse_ects(value: Any) -> tuple[Decimal | None, str | None]:
    """Parse an optional ECTS value, accepting a Danish decimal comma ("7,5")."""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "ects must be a number"
    text = value.strip().replace(",", ".") if isinstance(value, str) else str(value)
    try:
        ects = Decimal(text)
    except (InvalidOperation, ValueError):
        return None, "ects must be a number"
    if not ects.is_finite() or not Decimal("0") < ects <= Decimal("120"):
        return None, "ects must be greater than 0 and at most 120"
    return ects, None


def _parse_include(arguments: dict[str, Any]) -> tuple[list[str], str | None]:
    value = arguments.get("include")
    if value is None:
        return [], None
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return [], "include must be a list of field names"
    fields = list(dict.fromkeys(item.strip().casefold() for item in value))
    unknown = [field for field in fields if field not in _INCLUDE_FIELDS]
    if unknown:
        return [], (
            f"include contains unknown fields: {', '.join(unknown)}; "
            f"allowed fields are {', '.join(_INCLUDE_FIELDS)}"
        )
    return fields, None


def _localized(course: Any, field: str, language: str | None) -> Any:
    """Prefer the requested language, then the other language, then the generic value."""
    primary, fallback = ("da", "en") if language == "da" else ("en", "da")
    return (
        getattr(course, f"{field}_{primary}")
        or getattr(course, f"{field}_{fallback}")
        or getattr(course, field)
    )


def _course_extras(course: Any, include: list[str], language: str | None) -> dict[str, Any]:
    return {
        field: (
            _localized(course, field, language)
            if field in _LOCALIZED_INCLUDE_FIELDS
            else getattr(course, field)
        )
        for field in include
    }


def _course_details_by_number(
    session: Any,
    course_numbers: list[str | None],
    academic_year: str,
    include: list[str],
    language: str | None,
) -> dict[str, dict[str, Any]]:
    """Load include fields for course numbers referenced by a plan with one query."""
    numbers = sorted({number for number in course_numbers if number})
    if not include or not numbers:
        return {}

    from app.models.course import Course
    from sqlalchemy import select

    courses = session.scalars(
        select(Course).where(
            Course.course_number.in_(numbers),
            Course.academic_year == academic_year,
        )
    )
    return {
        course.course_number: _course_extras(course, include, language)
        for course in courses
    }


def _close_matches(
    query: str,
    candidates: list[tuple[str, list[str] | None]],
    limit: int = 5,
) -> list[str]:
    """Suggest names whose name or alias resembles the query, without choosing one."""
    names_by_label: dict[str, str] = {}
    for name, aliases in candidates:
        for label in [name, *(aliases or [])]:
            names_by_label.setdefault(label.casefold(), name)
    matches = difflib.get_close_matches(
        query.casefold(), list(names_by_label), n=limit * 3, cutoff=0.4
    )
    return list(dict.fromkeys(names_by_label[match] for match in matches))[:limit]


def _course_data(course: Any, response_language: str | None) -> dict[str, Any]:
    """Serialize one course consistently for single and batch lookups."""
    localized_title = _localized(course, "title", response_language)
    localized_description = _localized(course, "description", response_language)
    localized_content = _localized(course, "content", response_language)
    localized_objectives = _localized(course, "learning_objectives", response_language)
    localized_prerequisites = _localized(course, "prerequisites", response_language)

    return {
        "course_number": course.course_number,
        "title": localized_title,
        "title_da": course.title_da,
        "title_en": course.title_en,
        "ects": float(course.ects) if course.ects else None,
        "level": course.level,
        "course_type": course.course_type,
        "language": course.language,
        "department": course.department,
        "period": course.period,
        "schedule": course.schedule,
        "campus": course.campus,
        "prerequisites": localized_prerequisites,
        "recommended_prerequisite_course_numbers": (
            course.recommended_prerequisite_course_numbers
        ),
        "mandatory_prerequisites": course.mandatory_prerequisites,
        "exam": course.exam,
        "evaluation": course.evaluation,
        "description": localized_description,
        "content": localized_content,
        "learning_objectives": localized_objectives,
        "course_responsible": course.course_responsible,
        "teachers": course.teachers,
        "responsible_people": course.responsible_people,
        "previous_course_numbers": course.previous_course_numbers,
        "source_url": course.source_url,
    }


def _handle_get_course(arguments: dict[str, Any]) -> dict[str, Any]:
    course_number = str(arguments.get("course_number", "")).strip()
    if not course_number or len(course_number) != 5 or not course_number.isdigit():
        return {"error": "course_number must be exactly 5 digits"}
    academic_year = _academic_year(arguments)
    if academic_year is None:
        return {"error": "academic_year must contain consecutive years, e.g. 2026-2027"}

    from app.database import SessionLocal
    from app.models.course import Course
    from sqlalchemy import select

    session = SessionLocal()
    try:
        course = session.execute(
            select(Course).where(
                Course.course_number == course_number,
                Course.academic_year == academic_year,
            )
        ).scalar_one_or_none()

        if not course:
            return {"error": f"Course {course_number} not found in {academic_year}"}

        return _course_data(
            course, _normalize_choice(arguments.get("response_language"), _LANGUAGE_ALIASES)
        )
    finally:
        session.close()


def _handle_get_courses(arguments: dict[str, Any]) -> dict[str, Any]:
    course_numbers = arguments.get("course_numbers")
    if not isinstance(course_numbers, list) or not 1 <= len(course_numbers) <= 50:
        return {"error": "course_numbers must contain between 1 and 50 course numbers"}
    if any(
        not isinstance(number, str) or not re.fullmatch(r"[0-9]{5}", number)
        for number in course_numbers
    ):
        return {"error": "every course number must contain exactly 5 digits"}

    academic_year = _academic_year(arguments)
    if academic_year is None:
        return {"error": "academic_year must contain consecutive years, e.g. 2026-2027"}
    response_language = _normalize_choice(arguments.get("response_language"), _LANGUAGE_ALIASES)
    if response_language not in {None, "da", "en"}:
        return {"error": "response_language must be 'da' or 'en'"}

    # Deduplicate without changing the model's requested order.
    requested_numbers = list(dict.fromkeys(course_numbers))

    from app.database import SessionLocal
    from app.models.course import Course
    from sqlalchemy import select

    session = SessionLocal()
    try:
        matches = session.scalars(
            select(Course).where(
                Course.course_number.in_(requested_numbers),
                Course.academic_year == academic_year,
            )
        ).all()
        courses_by_number = {course.course_number: course for course in matches}
        return {
            "academic_year": academic_year,
            "requested": len(requested_numbers),
            "returned": len(courses_by_number),
            "missing_course_numbers": [
                number for number in requested_numbers if number not in courses_by_number
            ],
            "courses": [
                _course_data(courses_by_number[number], response_language)
                for number in requested_numbers
                if number in courses_by_number
            ],
        }
    finally:
        session.close()


def _handle_search_courses(arguments: dict[str, Any]) -> dict[str, Any]:
    query = str(arguments.get("q", "")).strip()
    academic_year = _academic_year(arguments)
    if academic_year is None:
        return {"error": "academic_year must contain consecutive years, e.g. 2026-2027"}
    level = _normalize_choice(arguments.get("level"), _LEVEL_ALIASES)
    search_language = _normalize_choice(arguments.get("search_language"), _LANGUAGE_ALIASES)
    if search_language not in {"da", "en"}:
        return {"error": "search_language must be 'da' or 'en'"}
    result_mode = arguments.get("result_mode", "summary")
    if result_mode not in {"summary", "all"}:
        return {"error": "result_mode must be 'summary' or 'all'"}
    max_limit = 20 if result_mode == "summary" else 100
    try:
        default_limit = 10 if result_mode == "summary" else 100
        limit = max(1, min(int(arguments.get("limit", default_limit)), max_limit))
    except (TypeError, ValueError):
        return {"error": f"limit must be an integer between 1 and {max_limit}"}
    offset = arguments.get("offset", 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return {"error": "offset must be a non-negative integer"}
    if result_mode == "summary" and offset != 0:
        return {"error": "offset can only be used with result_mode='all'"}
    language = _normalize_choice(arguments.get("language"), _TEACHING_LANGUAGE_ALIASES)
    if language not in {None, "English", "Danish"}:
        return {"error": "language must be English or Danish"}
    period = arguments.get("period")
    if period is not None and not isinstance(period, str):
        return {"error": "period must be a string"}
    department = arguments.get("department")
    if department is not None:
        if not isinstance(department, str) or not department.strip():
            return {"error": "department must be a non-empty string"}
        department = department.strip()
    ects, ects_error = _parse_ects(arguments.get("ects"))
    if ects_error:
        return {"error": ects_error}
    include, include_error = _parse_include(arguments)
    if include_error:
        return {"error": include_error}

    from app.database import SessionLocal
    from app.services.department_service import display_department
    from app.services.search_service import search_courses

    session = SessionLocal()
    try:
        result = search_courses(
            session=session,
            q=query,
            academic_year=academic_year,
            ects=ects,
            level=level,
            period=period,
            department=department,
            language=language,
            search_language=search_language,
            search_all_languages=True,
            limit=limit,
            offset=offset,
            result_mode=result_mode,
        )

        selected_courses = sorted(
            result.courses[:limit],
            key=lambda item: item[0].course_number.casefold(),
        )
        courses = [
            {
                "course_number": course.course_number,
                "title": (
                    course.title_da or course.title_en or course.title
                    if search_language == "da"
                    else course.title_en or course.title_da or course.title
                ),
                "description": (
                    course.description_da or course.description_en or course.description
                    if search_language == "da"
                    else course.description_en or course.description_da or course.description
                ),
                "ects": float(course.ects) if course.ects else None,
                "level": course.level,
                "language": course.language,
                "period": course.period,
                "schedule": course.schedule,
                "department": display_department(
                    course.department,
                    course.department_code,
                ),
                "source_url": course.source_url,
                **_course_extras(course, include, search_language),
            }
            for course, _score in selected_courses
        ]

        return {
            "query": query,
            "search_language": search_language,
            "result_mode": result_mode,
            "count": result.count,
            "total_matches": result.count,
            "returned": len(courses),
            "offset": offset,
            "next_offset": (
                offset + len(courses)
                if result_mode == "all" and courses and offset + len(courses) < result.count
                else None
            ),
            "courses": courses,
        }
    finally:
        session.close()


def _handle_get_new_courses(arguments: dict[str, Any]) -> dict[str, Any]:
    academic_year = _academic_year(arguments)
    if academic_year is None:
        return {"error": "academic_year must contain consecutive years, e.g. 2026-2027"}
    response_language = _normalize_choice(arguments.get("response_language"), _LANGUAGE_ALIASES)
    if response_language not in {"da", "en"}:
        return {"error": "response_language must be 'da' or 'en'"}
    level = _normalize_choice(arguments.get("level"), _LEVEL_ALIASES)
    if level not in {None, "BSc", "MSc", "PhD"}:
        return {"error": "level must be BSc, MSc, or PhD"}
    query = str(arguments.get("q") or "").strip()
    ects, ects_error = _parse_ects(arguments.get("ects"))
    if ects_error:
        return {"error": ects_error}
    include, include_error = _parse_include(arguments)
    if include_error:
        return {"error": include_error}
    previous_academic_year = None
    if arguments.get("previous_academic_year") is not None:
        previous_academic_year = _normalize_academic_year(arguments["previous_academic_year"])
        if previous_academic_year is None:
            return {
                "error": "previous_academic_year must contain consecutive years, e.g. 2025-2026"
            }
    try:
        limit = max(1, min(int(arguments.get("limit", 200)), 200))
    except (TypeError, ValueError):
        return {"error": "limit must be an integer between 1 and 200"}

    from app.database import SessionLocal
    from app.services.course_change_service import CatalogComparisonError, get_new_courses

    session = SessionLocal()
    try:
        try:
            result = get_new_courses(
                session,
                academic_year,
                previous_academic_year,
                level=level,
                topic=query or None,
                ects=ects,
            )
        except CatalogComparisonError as exc:
            return {"error": str(exc)}

        courses = []
        for item in result.courses[:limit]:
            course = item.course
            title = (
                course.title_da or course.title_en or course.title
                if response_language == "da"
                else course.title_en or course.title_da or course.title
            )
            courses.append(
                {
                    "course_number": course.course_number,
                    "title": title,
                    "ects": float(course.ects) if course.ects is not None else None,
                    "level": course.level,
                    "classification": item.classification,
                    "previous_course_numbers": list(item.previous_course_numbers),
                    "source_url": course.source_url,
                    **_course_extras(course, include, response_language),
                }
            )
        return {
            "academic_year": result.academic_year,
            "previous_academic_year": result.previous_academic_year,
            "level": result.level,
            "query": result.topic,
            "ects": float(result.ects) if result.ects is not None else None,
            "total": len(result.courses),
            "created_count": result.created_count,
            "renumbered_count": result.renumbered_count,
            "returned": len(courses),
            "courses": courses,
        }
    finally:
        session.close()


def _handle_get_study_plan(arguments: dict[str, Any]) -> dict[str, Any]:
    program_name = str(arguments.get("program_name", "")).strip()
    if not program_name:
        return {"error": "program_name is required"}
    academic_year = _academic_year(arguments)
    if academic_year is None:
        return {"error": "academic_year must contain consecutive years, e.g. 2026-2027"}
    degree_type = _normalize_choice(arguments.get("degree_type"), _DEGREE_TYPE_ALIASES)
    if degree_type not in (None, "Bachelor", "Master"):
        return {"error": "degree_type must be Bachelor or Master"}
    response_language = _normalize_choice(arguments.get("response_language"), _LANGUAGE_ALIASES)
    if response_language not in {None, "da", "en"}:
        return {"error": "response_language must be 'da' or 'en'"}
    include, include_error = _parse_include(arguments)
    if include_error:
        return {"error": include_error}

    from app.database import SessionLocal
    from app.models.study_plan import StudyPlanRequirement, StudyPlanRequirementCourse, StudyPlanSection, StudyProgram
    from sqlalchemy import and_, func, or_, select
    from sqlalchemy.orm import selectinload

    session = SessionLocal()
    try:
        start_year = int(academic_year[:4])
        year_filter = or_(
            StudyProgram.academic_year == academic_year,
            and_(
                StudyProgram.academic_year.is_(None),
                or_(StudyProgram.valid_from_year.is_(None), StudyProgram.valid_from_year <= start_year),
                or_(StudyProgram.valid_to_year.is_(None), StudyProgram.valid_to_year >= start_year),
            ),
        )
        filters = [year_filter]
        if degree_type:
            filters.append(StudyProgram.degree_type == degree_type)
        options = (
            selectinload(StudyProgram.sections).selectinload(StudyPlanSection.courses),
            selectinload(StudyProgram.sections)
            .selectinload(StudyPlanSection.requirements)
            .selectinload(StudyPlanRequirement.course_links)
            .selectinload(StudyPlanRequirementCourse.course),
        )

        exact = select(StudyProgram).where(
            *filters, func.lower(StudyProgram.name) == program_name.casefold()
        ).options(*options)
        programs = list(session.scalars(exact).unique())
        if not programs:
            partial = select(StudyProgram).where(
                *filters, StudyProgram.name.ilike(f"%{program_name}%")
            ).options(*options).limit(3)
            programs = list(session.scalars(partial).unique())

        if len(programs) > 1:
            return {
                "error": "Study program name is ambiguous",
                "matches": [program.name for program in programs],
            }
        program = programs[0] if programs else None

        if not program:
            candidates = session.execute(
                select(StudyProgram.name, StudyProgram.aliases).where(*filters)
            ).all()
            return {
                "error": "Study program not found",
                "suggestions": _close_matches(program_name, [tuple(row) for row in candidates]),
            }

        sections = []
        for section in program.sections:
            section_data = {
                "name": section.name,
                "description": section.description,
                "courses": [
                    {
                        "course_number": c.course_number,
                        "title": c.title,
                        "ects": float(c.ects) if c.ects else None,
                        "ects_options": c.ects_options,
                        "schedule": c.schedule,
                        "source_url": c.source_url,
                        "requirement_role": c.requirement_role,
                    }
                    for c in section.courses
                ],
                "requirements": [
                    {
                        "requirement_type": r.requirement_type,
                        "description": r.description,
                        "required_ects": float(r.required_ects) if r.required_ects else None,
                        "required_count": r.required_count,
                        "is_subrequirement": r.parent_requirement_id is not None,
                        "courses": [
                            {
                                "course_number": link.course.course_number,
                                "title": link.course.title,
                                "ects": float(link.course.ects) if link.course.ects else None,
                                "ects_options": link.course.ects_options,
                                "schedule": link.course.schedule,
                                "source_url": link.course.source_url,
                                "requirement_role": link.course.requirement_role,
                            }
                            for link in r.course_links
                        ],
                    }
                    for r in section.requirements
                ],
            }
            sections.append(section_data)

        result = {
            "program_name": program.name,
            "degree_type": program.degree_type,
            "academic_year": program.academic_year or academic_year,
            "introduction": program.introduction,
            "source_url": program.source_url,
            "valid_from_year": program.valid_from_year,
            "valid_to_year": program.valid_to_year,
            "sections": sections,
        }
        if include:
            referenced_numbers = [
                course["course_number"]
                for section in sections
                for course in [
                    *section["courses"],
                    *(c for r in section["requirements"] for c in r["courses"]),
                ]
            ]
            result["course_details"] = _course_details_by_number(
                session, referenced_numbers, academic_year, include, response_language
            )
        return result
    finally:
        session.close()


def _handle_get_specializations(arguments: dict[str, Any]) -> dict[str, Any]:
    program_name = str(arguments.get("program_name", "")).strip()
    if not program_name:
        return {"error": "program_name is required"}
    academic_year = _academic_year(arguments)
    if academic_year is None:
        return {"error": "academic_year must contain consecutive years, e.g. 2026-2027"}
    specialization_name = str(arguments.get("specialization_name", "")).strip()
    response_language = _normalize_choice(arguments.get("response_language"), _LANGUAGE_ALIASES)
    if response_language not in {None, "da", "en"}:
        return {"error": "response_language must be 'da' or 'en'"}
    include, include_error = _parse_include(arguments)
    if include_error:
        return {"error": include_error}

    from app.database import SessionLocal
    from app.models.specialization import (
        SpecializationRequirement,
        SpecializationRequirementCourse,
        StudySpecialization,
    )
    from app.models.study_plan import StudyProgram
    from sqlalchemy import and_, func, or_, select
    from sqlalchemy.orm import selectinload

    session = SessionLocal()
    try:
        start_year = int(academic_year[:4])
        year_filter = or_(
            StudyProgram.academic_year == academic_year,
            and_(
                StudyProgram.academic_year.is_(None),
                or_(StudyProgram.valid_from_year.is_(None), StudyProgram.valid_from_year <= start_year),
                or_(StudyProgram.valid_to_year.is_(None), StudyProgram.valid_to_year >= start_year),
            ),
        )
        programs = list(
            session.scalars(
                select(StudyProgram).where(
                    year_filter,
                    StudyProgram.degree_type == "Master",
                    func.lower(StudyProgram.name) == program_name.casefold(),
                )
            )
        )
        if not programs:
            programs = list(
                session.scalars(
                    select(StudyProgram)
                    .where(
                        year_filter,
                        StudyProgram.degree_type == "Master",
                        StudyProgram.name.ilike(f"%{program_name}%"),
                    )
                    .limit(3)
                )
            )
        if len(programs) > 1:
            return {"error": "Study program name is ambiguous", "matches": [item.name for item in programs]}
        if not programs:
            candidates = session.execute(
                select(StudyProgram.name, StudyProgram.aliases).where(
                    year_filter, StudyProgram.degree_type == "Master"
                )
            ).all()
            return {
                "error": "Study program not found",
                "suggestions": _close_matches(program_name, [tuple(row) for row in candidates]),
            }
        program = programs[0]

        filters = [StudySpecialization.program_id == program.id]
        if specialization_name:
            filters.append(StudySpecialization.name.ilike(f"%{specialization_name}%"))
        options = (
            selectinload(StudySpecialization.courses),
            selectinload(StudySpecialization.requirements)
            .selectinload(SpecializationRequirement.course_links)
            .selectinload(SpecializationRequirementCourse.course),
        )
        specializations = list(
            session.scalars(
                select(StudySpecialization)
                .where(*filters)
                .options(*options)
                .order_by(StudySpecialization.position)
            ).unique()
        )
        if specialization_name and not specializations:
            available = session.scalars(
                select(StudySpecialization.name).where(StudySpecialization.program_id == program.id)
            ).all()
            return {
                "error": "Specialization not found",
                "program_name": program.name,
                "available_specializations": list(available),
            }

        result = {
            "program_name": program.name,
            "academic_year": program.academic_year or academic_year,
            "specializations_are_optional": True,
            "specializations": [
                {
                    "name": specialization.name,
                    "slug": specialization.slug,
                    "is_optional": True,
                    "description": specialization.description,
                    "source_url": specialization.source_url,
                    "courses": [
                        {
                            "course_number": course.course_number,
                            "title": course.title,
                            "ects": float(course.ects) if course.ects is not None else None,
                            "schedule": course.schedule,
                            "role": course.role,
                            "is_terminated": course.is_terminated,
                        }
                        for course in specialization.courses
                    ],
                    "requirements": [
                        {
                            "requirement_type": requirement.requirement_type,
                            "description": requirement.description,
                            "required_ects": (
                                float(requirement.required_ects)
                                if requirement.required_ects is not None
                                else None
                            ),
                            "required_count": requirement.required_count,
                            "courses": [
                                {
                                    "course_number": link.course.course_number,
                                    "title": link.course.title,
                                    "ects": float(link.course.ects) if link.course.ects is not None else None,
                                    "role": link.course.role,
                                    "is_terminated": link.course.is_terminated,
                                }
                                for link in sorted(
                                    requirement.course_links, key=lambda item: item.course.position
                                )
                            ],
                        }
                        for requirement in specialization.requirements
                    ],
                }
                for specialization in specializations
            ],
        }
        if include:
            referenced_numbers = [
                course["course_number"]
                for specialization in result["specializations"]
                for course in [
                    *specialization["courses"],
                    *(c for r in specialization["requirements"] for c in r["courses"]),
                ]
            ]
            result["course_details"] = _course_details_by_number(
                session, referenced_numbers, academic_year, include, response_language
            )
        return result
    finally:
        session.close()


_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "get_course": _handle_get_course,
    "get_courses": _handle_get_courses,
    "search_courses": _handle_search_courses,
    "get_new_courses": _handle_get_new_courses,
    "get_study_plan": _handle_get_study_plan,
    "get_specializations": _handle_get_specializations,
}


def _json_result(data: dict[str, Any], is_error: bool = False) -> CallToolResult:
    """Build a CallToolResult from a dict."""
    return CallToolResult(
        is_error=is_error,
        content=[
            {
                "type": "text",
                "text": json.dumps(data, ensure_ascii=False),
            }
        ],
    )


def _log_tool_call(
    name: str,
    arguments: dict[str, Any],
    result: CallToolResult,
    duration_seconds: float,
) -> None:
    """Log one line per tool call so calls per question can be measured.

    Only argument names and include fields are logged, never free-text values
    such as the user's search query.
    """
    include = arguments.get("include")
    include_fields = (
        [field for field in include if field in _INCLUDE_FIELDS]
        if isinstance(include, list)
        else []
    )
    response_chars = sum(len(getattr(item, "text", "")) for item in result.content)
    logger.info(
        "mcp_tool_call tool=%s arguments=%s include=%s is_error=%s response_chars=%d duration_ms=%d",
        name,
        ",".join(sorted(arguments)),
        ",".join(include_fields) or "-",
        result.is_error,
        response_chars,
        round(duration_seconds * 1000),
    )


# ---------------------------------------------------------------------------
# Callback handlers for Server.__init__
# ---------------------------------------------------------------------------


async def _on_list_tools(
    _ctx: ServerRequestContext[Any, Any],
    _params: PaginatedRequestParams | None,
) -> ListToolsResult:
    return ListToolsResult(tools=ALL_TOOLS)


async def _on_call_tool(
    _ctx: ServerRequestContext[Any, Any],
    params: CallToolRequestParams,
) -> CallToolResult:
    name = params.name
    arguments: dict[str, Any] = params.arguments or {}
    started = time.perf_counter()

    handler = _TOOL_HANDLERS.get(name)
    if handler is None:
        result = _json_result({"error": f"Unknown tool: {name}"}, is_error=True)
    else:
        try:
            data = await asyncio.to_thread(handler, arguments)
            result = _json_result(data, is_error="error" in data)
        except Exception as exc:
            logger.exception("Tool '%s' failed", name)
            result = _json_result({"error": f"Tool execution failed: {exc}"}, is_error=True)

    _log_tool_call(name, arguments, result, time.perf_counter() - started)
    return result


# ---------------------------------------------------------------------------
# MCP transport factory
# ---------------------------------------------------------------------------


class _BearerTokenMiddleware:
    """Minimal constant-time bearer authentication around the MCP ASGI app."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {key.lower(): value for key, value in scope.get("headers", [])}
            authorization = headers.get(b"authorization", b"").decode("latin-1")
            scheme, _, supplied_token = authorization.partition(" ")
            if scheme.casefold() != "bearer" or not hmac.compare_digest(supplied_token, self._token):
                response = JSONResponse(
                    {"error": "Unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def transport_security_for_url(server_url: str) -> TransportSecuritySettings:
    """Allow local test hosts plus the configured public MCP hostname."""
    allowed_hosts = ["127.0.0.1:*", "localhost:*", "testserver"]
    allowed_origins = ["http://127.0.0.1:*", "http://localhost:*"]
    parsed = urlsplit(server_url)
    if parsed.netloc:
        allowed_hosts.append(parsed.netloc)
        allowed_origins.append(f"{parsed.scheme}://{parsed.netloc}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


def create_mcp_transport(
    mcp_token: str,
    transport_security: TransportSecuritySettings | None = None,
) -> tuple[ASGIApp, StreamableHTTPSessionManager]:
    """Create a fresh MCP ASGI app and its one-shot session manager.

    Each FastAPI lifespan needs a new transport because the MCP SDK session
    manager deliberately cannot be restarted after shutdown.

    The returned app is configured with:
    - Streamable HTTP transport (stateless for serverless)
    - Bearer token authentication
    - DNS rebinding protection for production

    Parameters
    ----------
    mcp_token:
        The secret token that clients must present as ``Authorization: Bearer``.
    transport_security:
        Optional DNS-rebinding protection settings. Defaults to permissive
        settings for local development (will be overridden in production
        by the ``TransportSecuritySettings`` with allowed hosts).
    """
    server = Server(
        name="dtu_course_api",
        description="Read-only DTU course and study plan database tools.",
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
    )
    mcp_app = server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=transport_security or transport_security_for_url(""),
    )
    return _BearerTokenMiddleware(mcp_app, mcp_token), server.session_manager
