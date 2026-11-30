"""Tests for the MCP Streamable HTTP server at /mcp.

Covers:
- Authentication (401/403, Bearer token)
- Tool discovery (POST JSON-RPC tools/list)
- Tool calls: get_course, get_courses, search_courses, get_study_plan, get_specializations
- Input validation (missing fields, invalid course numbers, caps)
"""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
import anyio
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from starlette.applications import Starlette

from app.config import get_settings
from app.database import get_db
from app.main import app


@pytest.fixture
def test_client(db_session):
    """Override DB session for test client."""
    def override_db():
        yield db_session

    mcp_session_factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    app.dependency_overrides[get_db] = override_db
    with patch("app.database.SessionLocal", mcp_session_factory):
        with TestClient(app) as client:
            yield client
    app.dependency_overrides.clear()


def _auth_headers(token: str | None = None) -> dict[str, str]:
    if token is None:
        token = get_settings().mcp_token
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
    }


def _send_jsonrpc(test_client, method, params=None, request_id=1):
    """Helper to send a JSON-RPC request to the MCP endpoint."""
    payload = {
        "jsonrpc": "2.0",
        "method": method,
        "id": request_id,
    }
    if params is not None:
        payload["params"] = params
    return test_client.post(
        "/mcp",
        headers=_auth_headers(),
        json=payload,
    )


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


def test_mcp_without_authorization_returns_401(test_client):
    response = test_client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
    )
    assert response.status_code in (401, 403)


def test_mcp_with_wrong_token_returns_403(test_client):
    response = test_client.post(
        "/mcp",
        headers=_auth_headers("wrong-token"),
        json={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
    )
    assert response.status_code in (401, 403)


def test_mcp_with_valid_token_succeeds(test_client):
    mcp_token = get_settings().mcp_token
    response = test_client.post(
        "/mcp",
        headers=_auth_headers(mcp_token),
        json={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
    )
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Tool discovery
# ---------------------------------------------------------------------------


def test_discovery_returns_course_and_study_tools(test_client):
    response = _send_jsonrpc(test_client, "tools/list")
    assert response.status_code == 200

    body = response.json()
    tools = body["result"]["tools"]
    tool_names = {t["name"] for t in tools}
    assert tool_names == {
        "get_course",
        "get_courses",
        "search_courses",
        "get_new_courses",
        "get_study_plan",
        "get_specializations",
    }


def test_discovery_get_course_schema(test_client):
    response = _send_jsonrpc(test_client, "tools/list")
    body = response.json()
    tools = body["result"]["tools"]
    course_tool = next(t for t in tools if t["name"] == "get_course")
    assert "course_number" in course_tool["inputSchema"]["required"]
    assert "academic_year" in course_tool["inputSchema"]["required"]


def test_discovery_get_courses_schema(test_client):
    response = _send_jsonrpc(test_client, "tools/list")
    tools = response.json()["result"]["tools"]
    courses_tool = next(t for t in tools if t["name"] == "get_courses")
    assert "course_numbers" in courses_tool["inputSchema"]["required"]
    assert courses_tool["inputSchema"]["properties"]["course_numbers"]["maxItems"] == 50
    assert "academic_year" in courses_tool["inputSchema"]["required"]


def test_discovery_search_courses_schema(test_client):
    response = _send_jsonrpc(test_client, "tools/list")
    body = response.json()
    tools = body["result"]["tools"]
    search_tool = next(t for t in tools if t["name"] == "search_courses")
    assert "q" in search_tool["inputSchema"]["required"]
    assert "academic_year" in search_tool["inputSchema"]["required"]
    assert "level" in search_tool["inputSchema"]["properties"]
    assert "ects" in search_tool["inputSchema"]["properties"]
    assert "department" in search_tool["inputSchema"]["properties"]
    assert "search_language" in search_tool["inputSchema"]["required"]
    result_mode = search_tool["inputSchema"]["properties"]["result_mode"]
    assert result_mode["enum"] == ["summary", "all"]
    assert result_mode["default"] == "summary"


def test_discovery_get_new_courses_schema():
    from app.mcp_server.server import ALL_TOOLS

    change_tool = next(tool for tool in ALL_TOOLS if tool.name == "get_new_courses")
    assert "academic_year" in change_tool.input_schema["required"]
    assert "response_language" in change_tool.input_schema["required"]
    assert "previous_academic_year" in change_tool.input_schema["properties"]
    assert change_tool.input_schema["properties"]["level"]["enum"] == ["BSc", "MSc", "PhD"]
    assert "q" in change_tool.input_schema["properties"]
    assert "ects" in change_tool.input_schema["properties"]


def test_discovery_get_study_plan_schema(test_client):
    response = _send_jsonrpc(test_client, "tools/list")
    body = response.json()
    tools = body["result"]["tools"]
    plan_tool = next(t for t in tools if t["name"] == "get_study_plan")
    assert "program_name" in plan_tool["inputSchema"]["required"]
    assert "academic_year" in plan_tool["inputSchema"]["required"]


def test_discovery_get_specializations_schema(test_client):
    response = _send_jsonrpc(test_client, "tools/list")
    body = response.json()
    tools = body["result"]["tools"]
    specialization_tool = next(t for t in tools if t["name"] == "get_specializations")
    assert "program_name" in specialization_tool["inputSchema"]["required"]
    assert "academic_year" in specialization_tool["inputSchema"]["required"]
    assert "specialization_name" in specialization_tool["inputSchema"]["properties"]


# ---------------------------------------------------------------------------
# get_course tool
# ---------------------------------------------------------------------------


def _make_course(course_number="02450", academic_year="2026-2027", **kwargs):
    from app.models.course import Course, CourseTranslation
    from datetime import datetime, timezone

    defaults = {
        "title": "Introduction to Machine Learning",
        "title_en": "Introduction to Machine Learning",
        "title_da": "Introduktion til Machine Learning",
        "ects": 5,
        "level": "MSc",
        "course_type": "MSc",
        "language": "English",
        "department": "DTU Compute",
        "period": "E",
        "schedule": "E2A",
        "campus": "Campus Lyngby",
        "description": "Supervised learning and model evaluation",
        "description_da": "Datamodellering med beslutningstræer",
        "description_en": "Supervised learning and decision trees",
        "content": "machine learning algorithms",
        "content_da": "Maskinlæringsalgoritmer",
        "content_en": "Machine learning algorithms",
        "source_url": f"https://kurser.dtu.dk/course/{academic_year}/{course_number}",
        "content_hash": "a" * 64,
        "imported_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    }
    defaults.update(kwargs)
    translated_fields = (
        "title", "description", "content", "learning_objectives", "prerequisites",
        "mandatory_prerequisites", "teaching_methods", "literature", "remarks",
    )
    translations = {"da": {"language_code": "da-DK"}, "en": {"language_code": "en-GB"}}
    for field in translated_fields:
        generic = defaults.pop(field, None)
        translations["da"][field] = defaults.pop(f"{field}_da", None) or generic
        translations["en"][field] = defaults.pop(f"{field}_en", None) or generic
    defaults["course_number"] = course_number
    defaults["academic_year"] = academic_year
    return Course(
        **defaults,
        translations=[CourseTranslation(**values) for values in translations.values()],
    )


def test_get_course_valid_returns_course_json(test_client, db_session):
    db_session.add(
        _make_course(
            "02450",
            "2026-2027",
            course_responsible="Ada Lovelace",
            teachers="Ada Lovelace, Alan Turing",
            responsible_people=[
                {"name": "Ada Lovelace", "email": "ada@example.com", "primary": True},
                {"name": "Alan Turing", "email": "alan@example.com", "primary": False},
            ],
        )
    )
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "get_course",
        "arguments": {
            "course_number": "02450",
            "academic_year": "2026-2027",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert content["course_number"] == "02450"
    assert "title" in content
    assert content["ects"] is not None
    assert content["course_responsible"] == "Ada Lovelace"
    assert content["teachers"] == "Ada Lovelace, Alan Turing"
    assert content["responsible_people"][0]["email"] == "ada@example.com"


def test_get_course_handler_includes_responsible_people_without_http(db_session):
    from sqlalchemy.orm import sessionmaker

    from app.mcp_server.server import _handle_get_course

    db_session.add(
        _make_course(
            "02452",
            "2026-2027",
            course_responsible="Georgios Arvanitidis",
            teachers="Georgios Arvanitidis, Morten Mørup",
            responsible_people=[
                {"name": "Georgios Arvanitidis", "email": "gear@dtu.dk", "primary": True},
                {"name": "Morten Mørup", "email": "mmor@dtu.dk", "primary": False},
            ],
            recommended_prerequisite_course_numbers=["01017", "02101", "02105", "02180"],
        )
    )
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    with patch("app.database.SessionLocal", factory):
        content = _handle_get_course(
            {
                "course_number": "02452",
                "academic_year": "2026-2027",
                "response_language": "da",
            }
        )

    assert content["course_responsible"] == "Georgios Arvanitidis"
    assert content["teachers"] == "Georgios Arvanitidis, Morten Mørup"
    assert content["responsible_people"][1]["email"] == "mmor@dtu.dk"
    assert content["recommended_prerequisite_course_numbers"] == [
        "01017",
        "02101",
        "02105",
        "02180",
    ]


def test_get_course_not_found_returns_error(test_client):
    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "get_course",
        "arguments": {
            "course_number": "99999",
            "academic_year": "2026-2027",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert "error" in content


def test_get_course_invalid_course_number_returns_error(test_client):
    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "get_course",
        "arguments": {
            "course_number": "abc",
            "academic_year": "2026-2027",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert "error" in content


def test_get_course_wrong_academic_year_returns_error(test_client, db_session):
    db_session.add(_make_course("02450", "2025-2026"))
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "get_course",
        "arguments": {
            "course_number": "02450",
            "academic_year": "2020-2021",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert "error" in content


# ---------------------------------------------------------------------------
# get_courses tool
# ---------------------------------------------------------------------------


def test_get_courses_returns_requested_courses_in_one_call(db_session):
    from app.mcp_server.server import _handle_get_courses

    db_session.add_all([
        _make_course("02450", "2026-2027", level="MSc"),
        _make_course("02476", "2026-2027", level="MSc"),
    ])
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    with patch("app.database.SessionLocal", factory):
        content = _handle_get_courses({
            "course_numbers": ["02476", "99999", "02450", "02476"],
            "academic_year": "2026-2027",
            "response_language": "en",
        })

    assert content["requested"] == 3
    assert content["returned"] == 2
    assert content["missing_course_numbers"] == ["99999"]
    assert [course["course_number"] for course in content["courses"]] == ["02476", "02450"]
    assert all(course["level"] == "MSc" for course in content["courses"])


@pytest.mark.parametrize("course_numbers", [[], ["abcde"], ["02450"] * 51, "02450"])
def test_get_courses_rejects_invalid_course_number_lists(course_numbers):
    from app.mcp_server.server import _handle_get_courses

    content = _handle_get_courses({
        "course_numbers": course_numbers,
        "academic_year": "2026-2027",
    })
    assert "error" in content


# ---------------------------------------------------------------------------
# search_courses tool
# ---------------------------------------------------------------------------


def test_search_courses_returns_results(test_client, db_session):
    db_session.add(_make_course("02291", "2026-2027", title="System Integration", title_en="System Integration", title_da="Systemintegration"))
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "machine learning",
            "academic_year": "2026-2027",
            "search_language": "en",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert "courses" in content
    assert content["result_mode"] == "summary"
    assert content["next_offset"] is None


def test_search_courses_limits_results(test_client):
    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "",
            "academic_year": "2026-2027",
            "search_language": "en",
            "limit": 100,
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert content["returned"] <= 20


def test_search_courses_all_mode_exposes_pagination(test_client, db_session):
    db_session.add_all(
        [
            _make_course(
                "01001",
                "2026-2027",
                title_en="Artificial Intelligence One",
                title_da="Kunstig intelligens et",
            ),
            _make_course(
                "01002",
                "2026-2027",
                title_en="Artificial Intelligence Two",
                title_da="Kunstig intelligens to",
            ),
        ]
    )
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "artificial intelligence",
            "academic_year": "2026-2027",
            "search_language": "en",
            "result_mode": "all",
            "limit": 1,
        },
    })

    content = json.loads(response.json()["result"]["content"][0]["text"])
    assert content["result_mode"] == "all"
    assert content["count"] == content["total_matches"] == 2
    assert content["returned"] == 1
    assert content["next_offset"] == 1


def test_search_courses_returns_selected_results_in_ascending_course_number_order(
    test_client,
    db_session,
):
    db_session.add_all(
        [
            _make_course("02450", "2026-2027", title="Machine Learning"),
            _make_course("01418", "2026-2027", title="Applied Mathematics"),
        ]
    )
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "",
            "academic_year": "2026-2027",
            "search_language": "en",
        },
    })

    content = json.loads(response.json()["result"]["content"][0]["text"])
    assert [course["course_number"] for course in content["courses"]] == ["01418", "02450"]


def test_search_courses_with_level_filter(test_client, db_session):
    db_session.add(_make_course("02450", "2026-2027"))
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "",
            "academic_year": "2026-2027",
            "search_language": "en",
            "level": "MSc",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    for course_item in content["courses"]:
        assert course_item["level"] == "MSc"


def test_search_courses_with_department_filter(test_client, db_session):
    db_session.add_all(
        [
            _make_course(
                "02450", "2026-2027", department=None, department_code="1"
            ),
            _make_course(
                "10001", "2026-2027", department=None, department_code="10"
            ),
        ]
    )
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "machine learning",
            "academic_year": "2026-2027",
            "search_language": "en",
            "department": "Compute",
        },
    })

    assert response.status_code == 200
    content = json.loads(response.json()["result"]["content"][0]["text"])
    assert [course["course_number"] for course in content["courses"]] == ["02450"]
    assert content["courses"][0]["department"] == (
        "Department of Applied Mathematics and Computer Science"
    )


def test_search_courses_uses_requested_danish_text(test_client, db_session):
    db_session.add(_make_course("02450", "2026-2027"))
    db_session.commit()

    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "beslutningstræer",
            "academic_year": "2026-2027",
            "search_language": "da",
        },
    })

    content = json.loads(response.json()["result"]["content"][0]["text"])
    assert content["search_language"] == "da"
    assert content["courses"][0]["title"] == "Introduktion til Machine Learning"


# ---------------------------------------------------------------------------
# get_new_courses tool
# ---------------------------------------------------------------------------


def test_get_new_courses_distinguishes_created_and_renumbered(db_session, monkeypatch):
    import app.database
    from app.mcp_server.server import _handle_get_new_courses

    db_session.add_all(
        [
            _make_course("01001", "2025-2026"),
            _make_course("01002", "2025-2026"),
            _make_course("01001", "2026-2027"),
            _make_course("01003", "2026-2027"),
            _make_course(
                "01004",
                "2026-2027",
                previous_course_numbers=["01002"],
            ),
        ]
    )
    db_session.commit()
    monkeypatch.setattr(
        app.database,
        "SessionLocal",
        sessionmaker(bind=db_session.get_bind(), expire_on_commit=False),
    )

    content = _handle_get_new_courses(
        {
            "academic_year": "2026-2027",
            "response_language": "en",
        }
    )

    assert content["total"] == 2
    assert content["created_count"] == 1
    assert content["renumbered_count"] == 1
    assert [course["course_number"] for course in content["courses"]] == ["01003", "01004"]
    assert content["courses"][1]["previous_course_numbers"] == ["01002"]


def test_get_new_courses_filters_by_level(db_session, monkeypatch):
    import app.database
    from app.mcp_server.server import _handle_get_new_courses

    db_session.add_all(
        [
            _make_course("01001", "2025-2026", level="BSc"),
            _make_course("01003", "2026-2027", level="BSc"),
            _make_course("01004", "2026-2027", level="MSc"),
        ]
    )
    db_session.commit()
    monkeypatch.setattr(
        app.database,
        "SessionLocal",
        sessionmaker(bind=db_session.get_bind(), expire_on_commit=False),
    )

    content = _handle_get_new_courses(
        {
            "academic_year": "2026-2027",
            "response_language": "en",
            "level": "BSc",
        }
    )

    assert content["level"] == "BSc"
    assert [course["course_number"] for course in content["courses"]] == ["01003"]


def test_get_new_courses_filters_by_topic_and_ects(db_session, monkeypatch):
    import app.database
    from app.mcp_server.server import _handle_get_new_courses

    db_session.add_all(
        [
            _make_course("01001", "2025-2026"),
            _make_course("01003", "2026-2027", ects=7.5),
            _make_course("01004", "2026-2027", ects=5),
            _make_course(
                "01005",
                "2026-2027",
                ects=7.5,
                title="Introduction to Physics",
                title_da="Introduktion til fysik",
                title_en="Introduction to Physics",
                content="wave equations",
                content_da="bølgeligninger",
                content_en="wave equations",
            ),
        ]
    )
    db_session.commit()
    monkeypatch.setattr(
        app.database,
        "SessionLocal",
        sessionmaker(bind=db_session.get_bind(), expire_on_commit=False),
    )

    content = _handle_get_new_courses(
        {
            "academic_year": "2026-2027",
            "response_language": "en",
            "q": "machine learning",
            "ects": 7.5,
        }
    )

    assert content["query"] == "machine learning"
    assert content["ects"] == 7.5
    assert [course["course_number"] for course in content["courses"]] == ["01003"]


# ---------------------------------------------------------------------------
# get_study_plan tool
# ---------------------------------------------------------------------------


def test_get_study_plan_not_found_returns_error(test_client):
    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "get_study_plan",
        "arguments": {
            "program_name": "nonexistent_program_xyz",
            "academic_year": "2026-2027",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert "error" in content


def test_get_study_plan_empty_name_returns_error(test_client):
    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "get_study_plan",
        "arguments": {
            "program_name": "",
            "academic_year": "2026-2027",
        },
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert "error" in content


# ---------------------------------------------------------------------------
# Unknown tool
# ---------------------------------------------------------------------------


def test_unknown_tool_returns_error(test_client):
    response = _send_jsonrpc(test_client, "tools/call", {
        "name": "delete_course",
        "arguments": {},
    })
    assert response.status_code == 200
    body = response.json()
    content = json.loads(body["result"]["content"][0]["text"])
    assert "error" in content


# ---------------------------------------------------------------------------
# Fewer tool calls: include fields, larger pages, input normalization, logging
# ---------------------------------------------------------------------------


def _tool_content(response) -> dict:
    return json.loads(response.json()["result"]["content"][0]["text"])


def _course_with_details(course_number: str, academic_year: str = "2026-2027", **kwargs):
    return _make_course(
        course_number,
        academic_year,
        prerequisites_en="Basic programming",
        prerequisites_da="Grundlæggende programmering",
        learning_objectives_en="Train a classifier",
        learning_objectives_da="Træne en klassifikator",
        exam="Written exam",
        evaluation="7-step scale",
        **kwargs,
    )


def test_discovery_exposes_include_on_list_tools():
    from app.mcp_server.server import ALL_TOOLS, _INCLUDE_FIELDS

    tools = {tool.name: tool.input_schema for tool in ALL_TOOLS}
    for name in ("search_courses", "get_new_courses", "get_study_plan", "get_specializations"):
        include = tools[name]["properties"]["include"]
        assert include["items"]["enum"] == list(_INCLUDE_FIELDS)
        assert "include" not in tools[name]["required"]
    assert tools["search_courses"]["properties"]["limit"]["maximum"] == 100


@pytest.mark.parametrize(("language", "prerequisites"), [
    ("en", "Basic programming"),
    ("da", "Grundlæggende programmering"),
])
def test_search_courses_include_returns_localized_fields(test_client, db_session, language, prerequisites):
    db_session.add(_course_with_details("02450"))
    db_session.commit()

    content = _tool_content(_send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "machine learning",
            "academic_year": "2026-2027",
            "search_language": language,
            "include": ["prerequisites", "exam"],
        },
    }))

    course = content["courses"][0]
    assert course["prerequisites"] == prerequisites
    assert course["exam"] == "Written exam"
    assert "learning_objectives" not in course


def test_search_courses_without_include_keeps_response_shape(test_client, db_session):
    db_session.add(_course_with_details("02450"))
    db_session.commit()

    content = _tool_content(_send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {"q": "machine learning", "academic_year": "2026-2027", "search_language": "en"},
    }))

    assert set(content["courses"][0]) == {
        "course_number", "title", "description", "ects", "level", "language",
        "period", "schedule", "department", "source_url",
    }


@pytest.mark.parametrize("include", [["grades"], [1], {"exam": True}])
def test_search_courses_rejects_invalid_include(test_client, include):
    content = _tool_content(_send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "machine learning",
            "academic_year": "2026-2027",
            "search_language": "en",
            "include": include,
        },
    }))

    assert "include" in content["error"]


def test_search_courses_all_mode_returns_up_to_100_courses_per_page(test_client, db_session):
    db_session.add_all([_make_course(f"01{index:03d}") for index in range(25)])
    db_session.commit()

    content = _tool_content(_send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "machine learning",
            "academic_year": "2026-2027",
            "search_language": "en",
            "result_mode": "all",
        },
    }))

    assert content["returned"] == 25
    assert content["next_offset"] is None


def test_get_courses_accepts_up_to_50_course_numbers(db_session):
    from app.mcp_server.server import _handle_get_courses

    db_session.add(_make_course("02450"))
    db_session.commit()
    numbers = ["02450", *(f"9{index:04d}" for index in range(49))]
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    with patch("app.database.SessionLocal", factory):
        content = _handle_get_courses({"course_numbers": numbers, "academic_year": "2026-2027"})

    assert content["requested"] == 50
    assert content["returned"] == 1


def test_get_new_courses_include_adds_fields(db_session, monkeypatch):
    import app.database
    from app.mcp_server.server import _handle_get_new_courses

    db_session.add_all([_make_course("01001", "2025-2026"), _course_with_details("01003")])
    db_session.commit()
    monkeypatch.setattr(
        app.database,
        "SessionLocal",
        sessionmaker(bind=db_session.get_bind(), expire_on_commit=False),
    )

    content = _handle_get_new_courses({
        "academic_year": "2026-2027",
        "response_language": "da",
        "include": ["prerequisites", "evaluation"],
    })

    course = content["courses"][0]
    assert course["prerequisites"] == "Grundlæggende programmering"
    assert course["evaluation"] == "7-step scale"


def _study_plan(course_numbers: list[str]):
    from app.models.study_plan import (
        StudyPlanCourse,
        StudyPlanRequirement,
        StudyPlanRequirementCourse,
        StudyPlanSection,
        StudyProgram,
    )

    program = StudyProgram(
        slug="software-technology",
        name="Software Technology",
        degree_type="Bachelor",
        aliases=["Softwareteknologi"],
        academic_year="2026-2027",
        source_url="https://example.test/software-technology",
        content_hash="a" * 64,
    )
    section = StudyPlanSection(program=program, name="Mandatory courses", position=0)
    plan_courses = [
        StudyPlanCourse(
            program=program,
            section=section,
            course_number=number,
            title=f"Course {number}",
            ects=5,
            ects_options=[],
            requirement_role="mandatory",
            position=position,
        )
        for position, number in enumerate(course_numbers)
    ]
    requirement = StudyPlanRequirement(
        program=program,
        section=section,
        requirement_type="all_of",
        description="Take all courses",
        position=0,
    )
    requirement.course_links = [StudyPlanRequirementCourse(course=course) for course in plan_courses]
    return program


def test_get_study_plan_include_returns_course_details_once_per_course(db_session):
    from app.mcp_server.server import _handle_get_study_plan

    db_session.add_all([_study_plan(["02450", "99999"]), _course_with_details("02450")])
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    with patch("app.database.SessionLocal", factory):
        content = _handle_get_study_plan({
            "program_name": "Software Technology",
            "academic_year": "2026-2027",
            "include": ["prerequisites"],
            "response_language": "en",
        })

    assert content["course_details"] == {"02450": {"prerequisites": "Basic programming"}}
    assert "prerequisites" not in content["sections"][0]["courses"][0]


def test_get_study_plan_without_include_has_no_course_details(db_session):
    from app.mcp_server.server import _handle_get_study_plan

    db_session.add(_study_plan(["02450"]))
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    with patch("app.database.SessionLocal", factory):
        content = _handle_get_study_plan({"program_name": "Software Technology", "academic_year": "2026-2027"})

    assert "course_details" not in content


def test_get_study_plan_not_found_suggests_close_names_without_choosing(db_session):
    from app.mcp_server.server import _handle_get_study_plan

    db_session.add(_study_plan(["02450"]))
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    with patch("app.database.SessionLocal", factory):
        content = _handle_get_study_plan({"program_name": "Sofware Tecnology", "academic_year": "2026/2027"})

    assert content["error"] == "Study program not found"
    assert content["suggestions"] == ["Software Technology"]
    assert "sections" not in content


@pytest.mark.parametrize("value", [
    "2026-2027", "2026/2027", "2026\u20132027", "2026-27", "26/27", " 2026 / 2027 ",
])
def test_academic_year_spellings_are_normalized(value):
    from app.mcp_server.server import _normalize_academic_year

    assert _normalize_academic_year(value) == "2026-2027"


@pytest.mark.parametrize("value", ["2026-2028", "2026", "abc", "2027-2026", None, 2026])
def test_invalid_academic_years_are_still_rejected(value):
    from app.mcp_server.server import _normalize_academic_year

    assert _normalize_academic_year(value) is None


def test_century_rollover_academic_year_is_normalized():
    from app.mcp_server.server import _normalize_academic_year

    assert _normalize_academic_year("2099/00") == "2099-2100"


@pytest.mark.parametrize(("aliases_name", "value", "expected"), [
    ("_LANGUAGE_ALIASES", "da-DK", "da"),
    ("_LANGUAGE_ALIASES", "Dansk", "da"),
    ("_LANGUAGE_ALIASES", "English", "en"),
    ("_LEVEL_ALIASES", "Master", "MSc"),
    ("_LEVEL_ALIASES", "kandidat", "MSc"),
    ("_LEVEL_ALIASES", "Bachelor", "BSc"),
    ("_DEGREE_TYPE_ALIASES", "MSc", "Master"),
    ("_DEGREE_TYPE_ALIASES", "kandidat", "Master"),
    ("_DEGREE_TYPE_ALIASES", "BSc", "Bachelor"),
    ("_LANGUAGE_ALIASES", "fr", "fr"),
])
def test_choice_spellings_are_normalized(aliases_name, value, expected):
    import app.mcp_server.server as server

    assert server._normalize_choice(value, getattr(server, aliases_name)) == expected


def test_ects_accepts_danish_decimal_comma():
    from decimal import Decimal

    from app.mcp_server.server import _parse_ects

    assert _parse_ects("7,5") == (Decimal("7.5"), None)
    assert _parse_ects(None) == (None, None)


@pytest.mark.parametrize("value", ["abc", "NaN", 0, 121, True])
def test_invalid_ects_is_still_rejected(value):
    from app.mcp_server.server import _parse_ects

    ects, error = _parse_ects(value)
    assert ects is None
    assert error


def test_search_courses_accepts_common_input_spellings(test_client, db_session):
    db_session.add(_make_course("02450"))
    db_session.commit()

    content = _tool_content(_send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "beslutningstræer",
            "academic_year": "2026/2027",
            "search_language": "da-DK",
            "level": "Master",
            "ects": "5,0",
        },
    }))

    assert "error" not in content
    assert content["search_language"] == "da"
    assert [course["course_number"] for course in content["courses"]] == ["02450"]


def test_search_courses_still_rejects_unknown_language(test_client):
    content = _tool_content(_send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {"q": "x", "academic_year": "2026-2027", "search_language": "fr"},
    }))

    assert "search_language" in content["error"]


def test_tool_calls_are_logged_without_free_text(test_client, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="app.mcp_server.server")

    _send_jsonrpc(test_client, "tools/call", {
        "name": "search_courses",
        "arguments": {
            "q": "secret student topic",
            "academic_year": "2026-2027",
            "search_language": "en",
            "include": ["exam"],
        },
    })

    lines = [record.getMessage() for record in caplog.records if "mcp_tool_call" in record.getMessage()]
    assert len(lines) == 1
    assert "tool=search_courses" in lines[0]
    assert "include=exam" in lines[0]
    assert "is_error=False" in lines[0]
    assert "secret student topic" not in lines[0]
