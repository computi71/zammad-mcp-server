"""Tests for the extended API coverage (all documented Zammad endpoints)."""

import base64
import json
from typing import Any

import pytest
import respx
from httpx import Response

from zammad_mcp_server import server as server_module
from zammad_mcp_server.access_control import TOOL_CATEGORIES
from zammad_mcp_server.client import ZammadClient
from zammad_mcp_server.models import (
    ArticleCreateRequest,
    ArticleSender,
    TicketCreateRequest,
    TicketUpdateRequest,
)
from zammad_mcp_server.server import mcp

BASE_URL = "http://test-zammad.local/api/v1"


def make_client() -> ZammadClient:
    """Create a client pointing at the test instance."""
    return ZammadClient(url="http://test-zammad.local", http_token="test-token")


# ============== Consistency between tools and access control ==============

class TestToolRegistry:
    """Every MCP tool must have an access control category and vice versa."""

    async def _registered_tool_names(self) -> set[str]:
        return {tool.name for tool in await mcp.list_tools()}

    async def test_all_tools_have_categories(self) -> None:
        registered = await self._registered_tool_names()
        categorized = set(TOOL_CATEGORIES.keys())

        missing_category = registered - categorized
        assert not missing_category, f"Tools without category: {sorted(missing_category)}"

    async def test_all_categories_have_tools(self) -> None:
        registered = await self._registered_tool_names()
        categorized = set(TOOL_CATEGORIES.keys())

        stale_entries = categorized - registered
        assert not stale_entries, f"Categories without tool: {sorted(stale_entries)}"

    def test_every_tool_function_exists(self) -> None:
        for tool_name in TOOL_CATEGORIES:
            assert callable(getattr(server_module, tool_name, None)), (
                f"No function for tool {tool_name}"
            )


# ============== Ticket extensions ==============

class TestTicketExtensions:
    """Tests for list_tickets, summary and extended update."""

    @respx.mock
    def test_list_tickets(self) -> None:
        route = respx.get(f"{BASE_URL}/tickets").mock(
            return_value=Response(200, json=[{"id": 1, "title": "T"}])
        )
        result = make_client().list_tickets(page=2, per_page=10)

        assert result == [{"id": 1, "title": "T"}]
        assert route.calls.last.request.url.params["page"] == "2"

    @respx.mock
    def test_get_ticket_summary_pending(self) -> None:
        respx.post(f"{BASE_URL}/tickets/5/summarize").mock(
            return_value=Response(200, json=None)
        )
        assert make_client().get_ticket_summary(5) is None

    @respx.mock
    def test_update_ticket_with_article_and_pending_time(self) -> None:
        # The state is checked against the installation, so /ticket_states
        # has to answer.
        respx.get(f"{BASE_URL}/ticket_states").mock(
            return_value=Response(
                200,
                json=[
                    {"id": 3, "name": "pending reminder", "active": True},
                ],
            )
        )
        route = respx.put(f"{BASE_URL}/tickets/7").mock(
            return_value=Response(200, json={"id": 7, "title": "T"})
        )
        request = TicketUpdateRequest.model_validate(
            {
                "state": "pending reminder",
                "pending_time": "2026-08-01T09:00:00",
                "article_body": "Warten auf Kunde",
                "article_internal": True,
            }
        )
        make_client().update_ticket(7, request)

        sent = json.loads(route.calls.last.request.content)
        assert sent["pending_time"].startswith("2026-08-01T09:00:00")
        assert sent["article"] == {"body": "Warten auf Kunde", "type": "note", "internal": True}

    @respx.mock
    def test_update_ticket_accepts_a_state_the_installation_defines(self) -> None:
        """A state that is not one of Zammad's built-ins must reach the API.

        Half the states of a grown installation are its own. They used to be
        dropped silently: the call returned HTTP 200 and changed nothing.
        """
        respx.get(f"{BASE_URL}/ticket_states").mock(
            return_value=Response(
                200,
                json=[
                    {"id": 2, "name": "open", "active": True},
                    {"id": 12, "name": "Spam", "active": True},
                ],
            )
        )
        route = respx.put(f"{BASE_URL}/tickets/7").mock(
            return_value=Response(200, json={"id": 7, "title": "T"})
        )
        request = TicketUpdateRequest.model_validate({"state": "Spam"})
        make_client().update_ticket(7, request)

        assert json.loads(route.calls.last.request.content)["state"] == "Spam"

    @respx.mock
    def test_update_ticket_rejects_an_unknown_state(self) -> None:
        """An unknown state must raise and name the valid ones."""
        respx.get(f"{BASE_URL}/ticket_states").mock(
            return_value=Response(
                200,
                json=[
                    {"id": 2, "name": "open", "active": True},
                    {"id": 12, "name": "Spam", "active": True},
                ],
            )
        )
        respx.put(f"{BASE_URL}/tickets/7").mock(
            return_value=Response(200, json={"id": 7, "title": "T"})
        )
        request = TicketUpdateRequest.model_validate({"state": "clsoed"})

        with pytest.raises(ValueError, match="Unknown ticket state 'clsoed'") as exc:
            make_client().update_ticket(7, request)
        assert "Spam" in str(exc.value)

    @respx.mock
    def test_create_ticket_opens_with_the_reporter_as_sender(self) -> None:
        """The opening article belongs to the reporter, not to the agent.

        Without sender and origin_by_id the article ends up as 'Agent', which
        is wrong for anything that was reported: the ticket then reads as if
        the agent had written to himself.
        """
        route = respx.post(f"{BASE_URL}/tickets").mock(
            return_value=Response(201, json={"id": 9, "title": "Fault"})
        )
        request = TicketCreateRequest(
            title="Fault",
            group="IT-Hotline",
            customer="reporter",
            owner="agent",
            article_body="Upload fails with HTTP 500.",
            article_sender=ArticleSender.CUSTOMER,
            article_origin_by_id=168,
            article_content_type="text/plain",
        )
        make_client().create_ticket(request)

        sent = json.loads(route.calls.last.request.content)
        assert sent["customer"] == "reporter"
        assert sent["owner"] == "agent"
        assert sent["article"]["sender"] == "Customer"
        assert sent["article"]["origin_by_id"] == 168
        assert sent["article"]["content_type"] == "text/plain"
        assert sent["article"]["body"] == "Upload fails with HTTP 500."

    @respx.mock
    def test_create_ticket_leaves_the_article_subject_empty(self) -> None:
        """No implicit fallback to the title.

        The web UI leaves the subject empty; deriving it from the title made
        every ticket created through the API carry its title twice.
        """
        route = respx.post(f"{BASE_URL}/tickets").mock(
            return_value=Response(201, json={"id": 9, "title": "Fault"})
        )
        request = TicketCreateRequest(
            title="Fault",
            group="IT-Hotline",
            article_body="Some text",
        )
        make_client().create_ticket(request)

        assert "subject" not in json.loads(route.calls.last.request.content)["article"]


# ============== Articles and attachments ==============

class TestArticleExtensions:
    """Tests for single article, attachments and extended create."""

    @respx.mock
    def test_get_article(self) -> None:
        respx.get(f"{BASE_URL}/ticket_articles/42").mock(
            return_value=Response(200, json={"id": 42, "ticket_id": 1, "body": "Hi"})
        )
        article = make_client().get_article(42)
        assert article.id == 42

    @respx.mock
    def test_get_article_attachment(self) -> None:
        respx.get(f"{BASE_URL}/ticket_attachment/1/2/3").mock(
            return_value=Response(
                200, content=b"PDFDATA", headers={"Content-Type": "application/pdf"}
            )
        )
        content, content_type = make_client().get_article_attachment(1, 2, 3)
        assert content == b"PDFDATA"
        assert content_type == "application/pdf"

    @respx.mock
    def test_create_article_with_attachment_and_content_type(self) -> None:
        route = respx.post(f"{BASE_URL}/ticket_articles").mock(
            return_value=Response(201, json={"id": 9, "ticket_id": 1, "body": "x"})
        )
        attachment = {
            "filename": "info.txt",
            "data": base64.b64encode(b"hello").decode(),
            "mime-type": "text/plain",
        }
        request = ArticleCreateRequest(
            ticket_id=1,
            body="<b>Hallo</b>",
            content_type="text/html",
            attachments=[attachment],
            origin_by_id=7,
        )
        make_client().create_article(request)

        sent = json.loads(route.calls.last.request.content)
        assert sent["content_type"] == "text/html"
        assert sent["origin_by_id"] == 7
        assert sent["attachments"] == [attachment]


# ============== Tags, links, mentions ==============

class TestTagsLinksMentions:
    """Tests for tag, link and mention operations."""

    @respx.mock
    def test_get_ticket_tags(self) -> None:
        respx.get(f"{BASE_URL}/tags").mock(
            return_value=Response(200, json={"tags": ["vip", "hardware"]})
        )
        assert make_client().get_ticket_tags(1) == ["vip", "hardware"]

    @respx.mock
    def test_add_and_remove_ticket_tag(self) -> None:
        add_route = respx.post(f"{BASE_URL}/tags/add").mock(
            return_value=Response(200, json={})
        )
        remove_route = respx.request("DELETE", f"{BASE_URL}/tags/remove").mock(
            return_value=Response(200, json={})
        )
        client = make_client()
        assert client.add_ticket_tag(1, "vip") is True
        assert client.remove_ticket_tag(1, "vip") is True

        assert json.loads(add_route.calls.last.request.content) == {
            "item": "vip",
            "object": "Ticket",
            "o_id": 1,
        }
        assert remove_route.called

    @respx.mock
    def test_tag_admin_operations(self) -> None:
        respx.get(f"{BASE_URL}/tag_list").mock(
            return_value=Response(200, json=[{"id": 1, "name": "vip", "count": 3}])
        )
        respx.post(f"{BASE_URL}/tag_list").mock(return_value=Response(200, json={}))
        respx.put(f"{BASE_URL}/tag_list/1").mock(return_value=Response(200, json={}))
        respx.request("DELETE", f"{BASE_URL}/tag_list/1").mock(
            return_value=Response(200, json={})
        )

        client = make_client()
        assert client.list_tags()[0]["name"] == "vip"
        client.create_tag("neu")
        client.rename_tag(1, "wichtig")
        assert client.delete_tag(1) is True

    @respx.mock
    def test_add_ticket_link(self) -> None:
        route = respx.post(f"{BASE_URL}/links/add").mock(
            return_value=Response(200, json={})
        )
        make_client().add_ticket_link(10, "20230101", link_type="child")

        sent = json.loads(route.calls.last.request.content)
        assert sent["link_type"] == "child"
        assert sent["link_object_target_value"] == 10
        assert sent["link_object_source_number"] == "20230101"

    @respx.mock
    def test_list_mentions_filters_by_ticket(self) -> None:
        respx.get(f"{BASE_URL}/mentions").mock(
            return_value=Response(
                200,
                json={
                    "mentions": [
                        {"id": 1, "mentionable_type": "Ticket", "mentionable_id": 5},
                        {"id": 2, "mentionable_type": "Ticket", "mentionable_id": 6},
                    ]
                },
            )
        )
        mentions = make_client().list_mentions(ticket_id=5)
        assert [m["id"] for m in mentions] == [1]


# ============== Time accounting entry management ==============

class TestTimeAccountingManagement:
    """Tests for single entry get, update and delete."""

    @respx.mock
    def test_update_time_accounting(self) -> None:
        route = respx.put(f"{BASE_URL}/tickets/1/time_accountings/2").mock(
            return_value=Response(200, json={"id": 2, "time_unit": "45.0"})
        )
        result = make_client().update_time_accounting(1, 2, time_unit=45)

        assert result["time_unit"] == "45.0"
        assert json.loads(route.calls.last.request.content) == {"time_unit": "45"}

    @respx.mock
    def test_delete_time_accounting(self) -> None:
        respx.request("DELETE", f"{BASE_URL}/tickets/1/time_accountings/2").mock(
            return_value=Response(200, json={})
        )
        assert make_client().delete_time_accounting(1, 2) is True


# ============== Checklists ==============

class TestChecklists:
    """Tests for checklists, items and templates."""

    @respx.mock
    def test_create_checklist_from_template(self) -> None:
        route = respx.post(f"{BASE_URL}/checklists").mock(
            return_value=Response(200, json={"id": 3, "ticket_id": 1})
        )
        make_client().create_checklist(1, template_id=4)
        assert json.loads(route.calls.last.request.content) == {
            "ticket_id": 1,
            "template_id": 4,
        }

    @respx.mock
    def test_update_checklist_item(self) -> None:
        route = respx.patch(f"{BASE_URL}/checklist_items/8").mock(
            return_value=Response(200, json={"id": 8, "checked": True})
        )
        make_client().update_checklist_item(8, checked=True)
        assert json.loads(route.calls.last.request.content) == {"checked": True}

    @respx.mock
    def test_create_checklist_template(self) -> None:
        route = respx.post(f"{BASE_URL}/checklist_templates").mock(
            return_value=Response(200, json={"id": 1})
        )
        make_client().create_checklist_template("Onboarding", ["Schritt 1", "Schritt 2"])
        sent = json.loads(route.calls.last.request.content)
        assert sent["items"] == ["Schritt 1", "Schritt 2"]


# ============== Users, organizations, groups ==============

class TestDirectoryExtensions:
    """Tests for list users/orgs and group update/delete."""

    @respx.mock
    def test_list_users(self) -> None:
        respx.get(f"{BASE_URL}/users").mock(
            return_value=Response(200, json=[{"id": 1, "login": "agent"}])
        )
        users = make_client().list_users()
        assert users[0].id == 1

    @respx.mock
    def test_list_organizations(self) -> None:
        respx.get(f"{BASE_URL}/organizations").mock(
            return_value=Response(200, json=[{"id": 1, "name": "WEGU"}])
        )
        orgs = make_client().list_organizations()
        assert orgs[0].name == "WEGU"

    @respx.mock
    def test_update_and_delete_group(self) -> None:
        respx.put(f"{BASE_URL}/groups/2").mock(
            return_value=Response(200, json={"id": 2, "name": "IT", "active": True})
        )
        respx.request("DELETE", f"{BASE_URL}/groups/2").mock(
            return_value=Response(200, json={})
        )
        client = make_client()
        assert client.update_group(2, name="IT").name == "IT"
        assert client.delete_group(2) is True

    @respx.mock
    def test_create_data_privacy_task(self) -> None:
        route = respx.post(f"{BASE_URL}/data_privacy_tasks").mock(
            return_value=Response(200, json={"id": 1, "state": "in process"})
        )
        make_client().create_data_privacy_task(99)
        assert json.loads(route.calls.last.request.content) == {
            "deletable_type": "User",
            "deletable_id": 99,
        }


# ============== Admin resources ==============

class TestAdminResources:
    """Tests for roles, notifications, object attributes, SLAs, calendars, tokens."""

    @respx.mock
    def test_roles(self) -> None:
        respx.get(f"{BASE_URL}/roles").mock(
            return_value=Response(200, json=[{"id": 1, "name": "Agent"}])
        )
        route = respx.post(f"{BASE_URL}/roles").mock(
            return_value=Response(201, json={"id": 5, "name": "Neu"})
        )
        client = make_client()
        assert client.list_roles()[0]["name"] == "Agent"
        client.create_role({"name": "Neu"})
        assert json.loads(route.calls.last.request.content) == {"name": "Neu"}

    @respx.mock
    def test_online_notifications(self) -> None:
        respx.get(f"{BASE_URL}/online_notifications").mock(
            return_value=Response(200, json=[{"id": 1, "seen": False}])
        )
        seen_route = respx.put(f"{BASE_URL}/online_notifications/1").mock(
            return_value=Response(200, json={"id": 1, "seen": True})
        )
        respx.post(f"{BASE_URL}/online_notifications/mark_all_as_read").mock(
            return_value=Response(200, json={})
        )
        client = make_client()
        assert client.list_online_notifications()[0]["id"] == 1
        client.mark_online_notification_seen(1)
        assert json.loads(seen_route.calls.last.request.content) == {"seen": True}
        assert client.mark_all_online_notifications_read() is True

    @respx.mock
    def test_object_attributes_and_migrations(self) -> None:
        respx.get(f"{BASE_URL}/object_manager_attributes").mock(
            return_value=Response(200, json=[{"id": 1, "name": "category"}])
        )
        migrate_route = respx.post(
            f"{BASE_URL}/object_manager_attributes_execute_migrations"
        ).mock(return_value=Response(200, json={}))

        client = make_client()
        assert client.list_object_attributes()[0]["name"] == "category"
        client.execute_object_migrations()
        assert migrate_route.called

    @respx.mock
    def test_state_and_priority_admin(self) -> None:
        respx.post(f"{BASE_URL}/ticket_states").mock(
            return_value=Response(201, json={"id": 10, "name": "wartet"})
        )
        respx.request("DELETE", f"{BASE_URL}/ticket_priorities/4").mock(
            return_value=Response(200, json={})
        )
        client = make_client()
        assert client.create_ticket_state({"name": "wartet", "state_type_id": 2})["id"] == 10
        assert client.delete_priority(4) is True

    @respx.mock
    def test_slas_and_calendars(self) -> None:
        respx.get(f"{BASE_URL}/slas").mock(
            return_value=Response(200, json=[{"id": 1, "name": "Standard"}])
        )
        respx.get(f"{BASE_URL}/calendars").mock(
            return_value=Response(200, json=[{"id": 1, "name": "Deutschland"}])
        )
        client = make_client()
        assert client.list_slas()[0]["name"] == "Standard"
        assert client.list_calendars()[0]["name"] == "Deutschland"

    @respx.mock
    def test_access_tokens(self) -> None:
        route = respx.post(f"{BASE_URL}/user_access_token").mock(
            return_value=Response(200, json={"token": "secret"})
        )
        result = make_client().create_access_token("MCP", ["ticket.agent"])
        assert result["token"] == "secret"
        assert json.loads(route.calls.last.request.content) == {
            "name": "MCP",
            "permission": ["ticket.agent"],
        }


# ============== Knowledge base ==============

class TestKnowledgeBase:
    """Tests for knowledge base answers and categories."""

    @respx.mock
    def test_kb_init(self) -> None:
        respx.post(f"{BASE_URL}/knowledge_bases/init").mock(
            return_value=Response(200, json={"KnowledgeBase": [{"id": 1}]})
        )
        assert make_client().kb_init()["KnowledgeBase"][0]["id"] == 1

    @respx.mock
    def test_get_kb_answer_with_contents(self) -> None:
        route = respx.get(f"{BASE_URL}/knowledge_bases/1/answers/2").mock(
            return_value=Response(200, json={"id": 2})
        )
        make_client().get_kb_answer(1, 2, include_contents=7)
        assert route.calls.last.request.url.params["include_contents"] == "7"

    @respx.mock
    def test_set_kb_answer_state_validates_input(self) -> None:
        client = make_client()
        try:
            client.set_kb_answer_state(1, 2, "hidden")
            raise AssertionError("expected ValueError")
        except ValueError:
            pass

    @respx.mock
    def test_set_kb_answer_state_publish(self) -> None:
        route = respx.post(f"{BASE_URL}/knowledge_bases/1/answers/2/publish").mock(
            return_value=Response(200, json={"id": 2})
        )
        make_client().set_kb_answer_state(1, 2, "publish")
        assert route.called


# ============== Access control environment parsing ==============

class TestAdminCategoriesEnv:
    """Tests for the new MCP_ADMIN_CATEGORIES environment variable."""

    def test_admin_categories_grant_admin(self, monkeypatch: Any) -> None:
        from zammad_mcp_server.access_control import AccessController

        monkeypatch.setenv("MCP_ALLOWED_CATEGORIES", "tickets,admin")
        monkeypatch.setenv("MCP_ADMIN_CATEGORIES", "admin")
        monkeypatch.delenv("MCP_DENIED_TOOLS", raising=False)
        monkeypatch.delenv("MCP_ALLOWED_GROUPS", raising=False)

        controller = AccessController.from_env()
        assert controller.can_admin("delete_sla") is True
        assert controller.can_admin("delete_ticket") is False
        assert controller.can_write("create_ticket") is True

    def test_admin_categories_cannot_enable_blocked_category(
        self, monkeypatch: Any
    ) -> None:
        from zammad_mcp_server.access_control import AccessController

        monkeypatch.setenv("MCP_ALLOWED_CATEGORIES", "tickets")
        monkeypatch.setenv("MCP_ADMIN_CATEGORIES", "users")
        monkeypatch.delenv("MCP_DENIED_TOOLS", raising=False)
        monkeypatch.delenv("MCP_ALLOWED_GROUPS", raising=False)

        controller = AccessController.from_env()
        assert controller.can_admin("delete_user") is False
        assert controller.can_read("get_user") is False

    def test_without_admin_categories_no_admin(self, monkeypatch: Any) -> None:
        from zammad_mcp_server.access_control import AccessController

        monkeypatch.setenv("MCP_ALLOWED_CATEGORIES", "tickets")
        monkeypatch.delenv("MCP_ADMIN_CATEGORIES", raising=False)
        monkeypatch.delenv("MCP_DENIED_TOOLS", raising=False)
        monkeypatch.delenv("MCP_ALLOWED_GROUPS", raising=False)

        controller = AccessController.from_env()
        assert controller.can_admin("delete_ticket") is False
        assert controller.can_write("create_ticket") is True
