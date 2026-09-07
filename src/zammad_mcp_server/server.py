"""Zammad MCP Server implementation using FastMCP."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastmcp import FastMCP

from zammad_mcp_server.access_control import AccessController, Permission
from zammad_mcp_server.client import NotFoundError, ZammadClient
from zammad_mcp_server.models import (
    ArticleCreateRequest,
    GroupCreateRequest,
    OrganizationCreateRequest,
    TicketCreateRequest,
    TicketUpdateRequest,
    UserCreateRequest,
)

logger = structlog.get_logger()

# Global state
_client: ZammadClient | None = None
_access_controller: AccessController | None = None


def get_client() -> ZammadClient:
    """Get the global Zammad client."""
    if _client is None:
        raise RuntimeError("Zammad client not initialized")
    return _client


def get_access_controller() -> AccessController:
    """Get the global access controller."""
    if _access_controller is None:
        raise RuntimeError("Access controller not initialized")
    return _access_controller


@asynccontextmanager
async def app_lifespan(server: FastMCP) -> AsyncIterator[dict[str, Any]]:
    """Manage application lifecycle."""
    global _client, _access_controller

    # Initialize
    try:
        _client = ZammadClient()
        _access_controller = AccessController.from_env()

        logger.info(
            "server_initialized",
            url=_client.url,
            allowed_tools=len(_access_controller.get_allowed_tools()),
        )

        yield {"client": _client, "access_controller": _access_controller}

    except Exception as e:
        logger.error("initialization_failed", error=str(e))
        raise

    finally:
        # Cleanup
        if _client:
            _client.close()
            logger.info("client_closed")


# Create FastMCP instance
mcp = FastMCP(
    "Zammad MCP Server",
    lifespan=app_lifespan,
)


# Helper function to check access
def check_access(tool_name: str, required_permission: Permission) -> None:
    """Check if access is allowed for a tool."""
    controller = get_access_controller()
    allowed = False

    if required_permission == Permission.ADMIN:
        allowed = controller.can_admin(tool_name)
    elif required_permission == Permission.WRITE:
        allowed = controller.can_write(tool_name)
    elif required_permission == Permission.READ_ONLY:
        allowed = controller.can_read(tool_name)

    controller.log_access(tool_name, allowed)

    if not allowed:
        raise PermissionError(f"Access denied for tool: {tool_name}")


# ==================== System Tools ====================

@mcp.tool()
def health_check() -> dict[str, Any]:
    """Check the health of the Zammad MCP Server and its connection to Zammad.

    Returns:
        Health status information including server status and connection details.
    """
    check_access("health_check", Permission.READ_ONLY)
    client = get_client()

    zammad_health = client.health_check()

    return {
        "mcp_server": "healthy",
        "zammad_connection": zammad_health,
        "allowed_tools_count": len(get_access_controller().get_allowed_tools()),
    }


@mcp.tool()
def get_server_info() -> dict[str, Any]:
    """Get information about the Zammad server.

    Returns:
        Server version, configuration, and status information.
    """
    check_access("get_server_info", Permission.READ_ONLY)
    client = get_client()
    return client.get_server_info()


@mcp.tool()
def get_allowed_tools() -> list[dict[str, str]]:
    """Get a list of all tools accessible to the current session.

    Returns:
        List of tools with their categories and permission levels.
    """
    check_access("get_allowed_tools", Permission.READ_ONLY)
    controller = get_access_controller()
    return controller.get_tool_info()


# ==================== Ticket Tools ====================

@mcp.tool()
def get_ticket(
    ticket_id: int,
    include_articles: bool = False,
) -> dict[str, Any]:
    """Get a specific ticket by ID.

    Args:
        ticket_id: The ID of the ticket to retrieve
        include_articles: Whether to include all articles/messages in the ticket

    Returns:
        Ticket details including metadata and optionally articles.
    """
    check_access("get_ticket", Permission.READ_ONLY)
    client = get_client()

    try:
        ticket = client.get_ticket(ticket_id, include_articles=include_articles)
    except NotFoundError:
        return {"error": f"Ticket {ticket_id} not found"}

    # Apply access control filtering
    filtered = get_access_controller().filter_ticket(ticket.model_dump())
    if filtered is None:
        return {"error": "Access denied for this ticket"}

    return filtered


@mcp.tool()
def search_tickets(
    query: str | None = None,
    state: str | None = None,
    priority: str | None = None,
    group: str | None = None,
    owner: str | None = None,
    customer: str | None = None,
    page: int = 1,
    per_page: int = 50,
) -> dict[str, Any]:
    """Search for tickets with various filters.

    Args:
        query: Full-text search query
        state: Filter by ticket state (e.g., 'open', 'closed', 'new')
        priority: Filter by priority (e.g., '1 low', '2 normal', '3 high')
        group: Filter by group name
        owner: Filter by owner email
        customer: Filter by customer email
        page: Page number for pagination
        per_page: Number of results per page (max 100)

    Returns:
        Search results with tickets and pagination info.
    """
    check_access("search_tickets", Permission.READ_ONLY)
    client = get_client()
    controller = get_access_controller()

    result = client.search_tickets(
        query=query,
        state=state,
        priority=priority,
        group=group,
        owner=owner,
        customer=customer,
        page=page,
        per_page=min(per_page, 100),
    )

    # Apply access control filtering
    filtered_items = []
    for item in result.items:
        ticket_dict = item.model_dump() if hasattr(item, 'model_dump') else item
        filtered = controller.filter_ticket(ticket_dict)
        if filtered:
            filtered_items.append(filtered)

    return {
        "tickets": filtered_items,
        "total_count": len(filtered_items),
        "page": page,
        "per_page": per_page,
        "total_pages": (len(filtered_items) + per_page - 1) // per_page,
    }


@mcp.tool()
def create_ticket(
    title: str,
    group: str,
    customer: str | None = None,
    owner: str | None = None,
    ticket_type: str | None = None,
    state: str | None = None,
    priority: str | None = None,
    article_subject: str | None = None,
    article_body: str | None = None,
    article_type: str = "note",
    article_internal: bool = False,
    article_sender: str | None = None,
    article_origin_by_id: int | None = None,
    article_content_type: str | None = None,
) -> dict[str, Any]:
    """Create a new ticket.

    Args:
        title: Ticket title/subject
        group: Group to assign the ticket to
        customer: Customer email or login. This is the person who has the
            problem, not the agent working on it.
        owner: Agent who processes the ticket (email or login)
        ticket_type: Ticket type as configured in Zammad (e.g. 'Problem',
            'Incident', 'Request'). Left unset uses the system default.
        state: Initial state (default: 'new'). Any state the installation
            defines is accepted; an unknown name raises an error listing the
            valid ones.
        priority: Priority level (e.g., '1 low', '2 normal', '3 high')
        article_subject: Subject for the initial article. Left unset the
            subject stays empty, which is what the web UI does.
        article_body: Body text for the initial article — the reported fault
            or the task belongs here
        article_type: Type of article (note, email, phone, web)
        article_internal: Whether the article is internal only. The opening
            article of a ticket should be visible, so leave this false.
        article_sender: 'Customer', 'Agent' or 'System'. The opening article
            of a reported fault belongs to the reporter, so 'Customer'.
        article_origin_by_id: Create the opening article on behalf of this
            user ID (requires ticket.agent permission)
        article_content_type: 'text/plain' or 'text/html'

    Returns:
        The created ticket details.
    """
    check_access("create_ticket", Permission.WRITE)
    client = get_client()

    from zammad_mcp_server.models import ArticleSender, ArticleType

    # Validate article type
    try:
        article_type_enum = ArticleType(article_type)
    except ValueError:
        article_type_enum = ArticleType.NOTE

    # An unknown sender must not be swallowed: it decides whom the article
    # belongs to, and a wrong owner makes the whole ticket wrong.
    sender_enum = None
    if article_sender:
        try:
            sender_enum = ArticleSender(article_sender)
        except ValueError as exc:
            valid = ", ".join(s.value for s in ArticleSender)
            raise ValueError(
                f"Unknown article sender {article_sender!r}. Valid: {valid}"
            ) from exc

    request = TicketCreateRequest(
        title=title,
        group=group,
        customer=customer,
        owner=owner,
        ticket_type=ticket_type,
        state=state,
        priority=priority,
        article_subject=article_subject,
        article_body=article_body,
        article_type=article_type_enum,
        article_internal=article_internal,
        article_sender=sender_enum,
        article_origin_by_id=article_origin_by_id,
        article_content_type=article_content_type,
    )

    ticket = client.create_ticket(request)
    return ticket.model_dump()


@mcp.tool()
def update_ticket(
    ticket_id: int,
    title: str | None = None,
    group: str | None = None,
    owner: str | None = None,
    state: str | None = None,
    priority: str | None = None,
    pending_time: str | None = None,
    article_body: str | None = None,
    article_type: str = "note",
    article_internal: bool = False,
) -> dict[str, Any]:
    """Update an existing ticket, optionally adding a new article in one call.

    Args:
        ticket_id: The ID of the ticket to update
        title: New title for the ticket
        group: New group to assign the ticket to
        owner: New owner (email or login)
        state: New state. Any state the installation defines is accepted;
            an unknown name raises an error listing the valid ones.
        priority: New priority level
        pending_time: Pending-until timestamp in ISO format (for pending states)
        article_body: Body of a new article added together with the update
        article_type: Type of the new article (note, email, phone, web)
        article_internal: Whether the new article is internal only

    Returns:
        The updated ticket details.
    """
    check_access("update_ticket", Permission.WRITE)
    client = get_client()

    from datetime import datetime

    from zammad_mcp_server.models import ArticleType

    # State and priority are passed through as plain strings and checked
    # against the installation in the client. They used to be coerced into a
    # fixed enum with contextlib.suppress(ValueError), which silently dropped
    # every state the installation had added of its own — the call returned
    # HTTP 200 and changed nothing.

    try:
        article_type_enum = ArticleType(article_type)
    except ValueError:
        article_type_enum = ArticleType.NOTE

    pending_time_parsed = None
    if pending_time:
        try:
            pending_time_parsed = datetime.fromisoformat(pending_time)
        except ValueError:
            return {"error": f"Invalid pending_time (ISO format expected): {pending_time}"}

    request = TicketUpdateRequest(
        title=title,
        group=group,
        owner=owner,
        state=state,
        priority=priority,
        pending_time=pending_time_parsed,
        article_body=article_body,
        article_type=article_type_enum,
        article_internal=article_internal,
    )

    ticket = client.update_ticket(ticket_id, request)
    return ticket.model_dump()


@mcp.tool()
def list_tickets(page: int = 1, per_page: int = 50) -> dict[str, Any]:
    """List tickets with pagination (without a search query).

    Args:
        page: Page number for pagination
        per_page: Number of results per page (max 100)

    Returns:
        List of tickets visible to the authenticated user.
    """
    check_access("list_tickets", Permission.READ_ONLY)
    client = get_client()
    controller = get_access_controller()

    tickets = client.list_tickets(page=page, per_page=min(per_page, 100))
    filtered = [t for t in (controller.filter_ticket(t) for t in tickets) if t]

    return {
        "tickets": filtered,
        "count": len(filtered),
        "page": page,
        "per_page": per_page,
    }


@mcp.tool()
def get_ticket_summary(ticket_id: int) -> dict[str, Any]:
    """Get the AI-generated summary of a ticket (Zammad ticket summary feature).

    If no summary exists yet, generation is triggered in the background;
    retry after roughly 30 seconds in that case.

    Args:
        ticket_id: The ID of the ticket

    Returns:
        The summary data, or a pending status while it is being generated.
    """
    check_access("get_ticket_summary", Permission.READ_ONLY)
    client = get_client()

    summary = client.get_ticket_summary(ticket_id)
    if summary is None:
        return {
            "ticket_id": ticket_id,
            "status": "generating",
            "hint": "Summary is being generated, retry in about 30 seconds.",
        }
    return summary


@mcp.tool()
def delete_ticket(ticket_id: int) -> dict[str, Any]:
    """Delete a ticket.

    Args:
        ticket_id: The ID of the ticket to delete

    Returns:
        Success status.
    """
    check_access("delete_ticket", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_ticket(ticket_id)
        return {"success": True, "message": f"Ticket {ticket_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Ticket {ticket_id} not found"}


@mcp.tool()
def get_ticket_articles(ticket_id: int) -> dict[str, Any]:
    """Get all articles (messages) for a ticket.

    Args:
        ticket_id: The ID of the ticket

    Returns:
        List of articles in the ticket.
    """
    check_access("get_ticket_articles", Permission.READ_ONLY)
    client = get_client()

    try:
        articles = client.get_ticket_articles(ticket_id)
        return {
            "ticket_id": ticket_id,
            "articles": [a.model_dump() for a in articles],
            "count": len(articles),
        }
    except NotFoundError:
        return {"error": f"Ticket {ticket_id} not found"}


@mcp.tool()
def create_article(
    ticket_id: int,
    body: str,
    subject: str | None = None,
    type: str = "note",
    internal: bool = False,
    to: str | None = None,
    cc: str | None = None,
    content_type: str | None = None,
    origin_by_id: int | None = None,
    attachments: list[dict[str, str]] | None = None,
    time_unit: float | None = None,
    time_accounting_type_id: int | None = None,
) -> dict[str, Any]:
    """Add a new article to an existing ticket.

    Args:
        ticket_id: The ID of the ticket to add the article to
        body: The content of the article
        subject: Subject line for the article
        type: Type of article (note, email, phone, web)
        internal: Whether this is an internal-only note
        to: Recipient email (for email type)
        cc: CC recipients (for email type)
        content_type: Body content type ('text/plain' or 'text/html')
        origin_by_id: Create the article on behalf of this user ID
            (e.g. for phone calls initiated by the customer)
        attachments: Attachments as a list of objects with keys
            'filename', 'data' (Base64 encoded) and 'mime-type'
        time_unit: Optional time to book in the unit configured in Zammad
            (for example minutes). On instances configured for minutes, pass
            60 for one hour. Booked as a time accounting entry linked to the
            new article.
        time_accounting_type_id: Optional time accounting type id

    Returns:
        The created article details.
    """
    check_access("create_article", Permission.WRITE)
    client = get_client()

    from zammad_mcp_server.models import ArticleType

    try:
        article_type_enum = ArticleType(type)
    except ValueError:
        article_type_enum = ArticleType.NOTE

    request = ArticleCreateRequest(
        ticket_id=ticket_id,
        body=body,
        subject=subject,
        type=article_type_enum,
        internal=internal,
        to=to,
        cc=cc,
        content_type=content_type,
        origin_by_id=origin_by_id,
        attachments=attachments,
        time_unit=time_unit,
        time_accounting_type_id=time_accounting_type_id,
    )

    article = client.create_article(request)
    return article.model_dump()


@mcp.tool()
def get_article(article_id: int) -> dict[str, Any]:
    """Get a single article (message) by its ID.

    Args:
        article_id: The ID of the article

    Returns:
        The article details.
    """
    check_access("get_article", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_article(article_id).model_dump()
    except NotFoundError:
        return {"error": f"Article {article_id} not found"}


@mcp.tool()
def get_article_attachment(
    ticket_id: int,
    article_id: int,
    attachment_id: int,
    max_bytes: int = 2_000_000,
) -> dict[str, Any]:
    """Download an attachment of a ticket article.

    Args:
        ticket_id: The ID of the ticket
        article_id: The ID of the article
        attachment_id: The ID of the attachment
        max_bytes: Maximum size to return (larger files are rejected)

    Returns:
        The attachment content, Base64 encoded, with content type and size.
    """
    check_access("get_article_attachment", Permission.READ_ONLY)
    client = get_client()

    import base64

    try:
        content, content_type = client.get_article_attachment(
            ticket_id, article_id, attachment_id
        )
    except NotFoundError:
        return {"error": f"Attachment {attachment_id} not found"}

    if len(content) > max_bytes:
        return {
            "error": f"Attachment is {len(content)} bytes, larger than max_bytes={max_bytes}",
            "size": len(content),
            "content_type": content_type,
        }

    return {
        "ticket_id": ticket_id,
        "article_id": article_id,
        "attachment_id": attachment_id,
        "content_type": content_type,
        "size": len(content),
        "data_base64": base64.b64encode(content).decode("ascii"),
    }


@mcp.tool()
def create_time_accounting(
    ticket_id: int,
    time_unit: float,
    type_id: int | None = None,
    article_id: int | None = None,
) -> dict[str, Any]:
    """Book a time accounting entry on a ticket.

    Args:
        ticket_id: The ID of the ticket to book time on
        time_unit: Amount of time in the unit configured in Zammad (for
            example minutes). On instances configured for minutes, pass 60
            for one hour.
        type_id: Optional time accounting type id
        article_id: Optional article to link the time entry to

    Returns:
        The created time accounting entry.
    """
    check_access("create_time_accounting", Permission.WRITE)
    client = get_client()
    return client.create_time_accounting(
        ticket_id=ticket_id,
        time_unit=time_unit,
        type_id=type_id,
        ticket_article_id=article_id,
    )


@mcp.tool()
def get_time_accountings(ticket_id: int) -> dict[str, Any]:
    """Get all time accounting entries booked on a ticket.

    Args:
        ticket_id: The ID of the ticket

    Returns:
        The list of time accounting entries and their total.
    """
    check_access("get_time_accountings", Permission.READ_ONLY)
    client = get_client()
    entries = client.get_time_accountings(ticket_id)

    def _to_float(value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    total = sum(_to_float(e.get("time_unit")) for e in entries)
    return {
        "ticket_id": ticket_id,
        "entries": entries,
        "count": len(entries),
        "total_time_unit": total,
    }


@mcp.tool()
def get_time_accounting(ticket_id: int, entry_id: int) -> dict[str, Any]:
    """Get a single time accounting entry of a ticket.

    Args:
        ticket_id: The ID of the ticket
        entry_id: The ID of the time accounting entry

    Returns:
        The time accounting entry.
    """
    check_access("get_time_accounting", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_time_accounting(ticket_id, entry_id)
    except NotFoundError:
        return {"error": f"Time accounting entry {entry_id} not found"}


@mcp.tool()
def update_time_accounting(
    ticket_id: int,
    entry_id: int,
    time_unit: float | None = None,
    type_id: int | None = None,
) -> dict[str, Any]:
    """Update a time accounting entry (requires admin.time_accounting in Zammad).

    Args:
        ticket_id: The ID of the ticket
        entry_id: The ID of the time accounting entry
        time_unit: New amount of time in the unit configured in Zammad
        type_id: New time accounting type id

    Returns:
        The updated time accounting entry.
    """
    check_access("update_time_accounting", Permission.WRITE)
    client = get_client()
    return client.update_time_accounting(
        ticket_id, entry_id, time_unit=time_unit, type_id=type_id
    )


@mcp.tool()
def delete_time_accounting(ticket_id: int, entry_id: int) -> dict[str, Any]:
    """Delete a time accounting entry (requires admin.time_accounting in Zammad).

    Args:
        ticket_id: The ID of the ticket
        entry_id: The ID of the time accounting entry

    Returns:
        Success status.
    """
    check_access("delete_time_accounting", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_time_accounting(ticket_id, entry_id)
        return {"success": True, "message": f"Time accounting entry {entry_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Time accounting entry {entry_id} not found"}


# ==================== Tag Tools ====================

@mcp.tool()
def get_ticket_tags(ticket_id: int) -> dict[str, Any]:
    """Get all tags attached to a ticket.

    Args:
        ticket_id: The ID of the ticket

    Returns:
        The list of tags.
    """
    check_access("get_ticket_tags", Permission.READ_ONLY)
    client = get_client()

    tags = client.get_ticket_tags(ticket_id)
    return {"ticket_id": ticket_id, "tags": tags, "count": len(tags)}


@mcp.tool()
def add_ticket_tag(ticket_id: int, tag: str) -> dict[str, Any]:
    """Attach a tag to a ticket (the tag is created if it does not exist).

    Args:
        ticket_id: The ID of the ticket
        tag: The tag name

    Returns:
        Success status.
    """
    check_access("add_ticket_tag", Permission.WRITE)
    client = get_client()
    client.add_ticket_tag(ticket_id, tag)
    return {"success": True, "ticket_id": ticket_id, "tag": tag}


@mcp.tool()
def remove_ticket_tag(ticket_id: int, tag: str) -> dict[str, Any]:
    """Detach a tag from a ticket.

    Args:
        ticket_id: The ID of the ticket
        tag: The tag name

    Returns:
        Success status.
    """
    check_access("remove_ticket_tag", Permission.WRITE)
    client = get_client()
    client.remove_ticket_tag(ticket_id, tag)
    return {"success": True, "ticket_id": ticket_id, "tag": tag}


@mcp.tool()
def search_tags(term: str) -> list[dict[str, Any]]:
    """Search existing tags by term (autocomplete).

    Args:
        term: The search term

    Returns:
        Matching tags.
    """
    check_access("search_tags", Permission.READ_ONLY)
    client = get_client()
    return client.search_tags(term)


@mcp.tool()
def list_tags() -> list[dict[str, Any]]:
    """List all tags with their usage counts (admin.tag permission in Zammad).

    Returns:
        All tags with counts.
    """
    check_access("list_tags", Permission.READ_ONLY)
    client = get_client()
    return client.list_tags()


@mcp.tool()
def create_tag(name: str) -> dict[str, Any]:
    """Create a tag in the admin tag list (admin.tag permission in Zammad).

    Args:
        name: The tag name

    Returns:
        The created tag.
    """
    check_access("create_tag", Permission.WRITE)
    client = get_client()
    return client.create_tag(name)


@mcp.tool()
def rename_tag(tag_id: int, name: str) -> dict[str, Any]:
    """Rename a tag in the admin tag list (admin.tag permission in Zammad).

    Args:
        tag_id: The ID of the tag
        name: The new tag name

    Returns:
        The updated tag.
    """
    check_access("rename_tag", Permission.WRITE)
    client = get_client()
    return client.rename_tag(tag_id, name)


@mcp.tool()
def delete_tag(tag_id: int) -> dict[str, Any]:
    """Delete a tag from the admin tag list (admin.tag permission in Zammad).

    Args:
        tag_id: The ID of the tag

    Returns:
        Success status.
    """
    check_access("delete_tag", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_tag(tag_id)
        return {"success": True, "message": f"Tag {tag_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Tag {tag_id} not found"}


# ==================== Link Tools ====================

@mcp.tool()
def get_ticket_links(ticket_id: int) -> dict[str, Any]:
    """Get all links of a ticket.

    Args:
        ticket_id: The ID of the ticket

    Returns:
        The links of the ticket including linked object references.
    """
    check_access("get_ticket_links", Permission.READ_ONLY)
    client = get_client()
    return client.get_ticket_links(ticket_id)


@mcp.tool()
def add_ticket_link(
    ticket_id: int,
    source_ticket_number: str,
    link_type: str = "normal",
) -> dict[str, Any]:
    """Link two tickets.

    Args:
        ticket_id: The ID of the target ticket
        source_ticket_number: The ticket *number* (not ID) of the source ticket
        link_type: Link type ('normal', 'parent' or 'child')

    Returns:
        Success status.
    """
    check_access("add_ticket_link", Permission.WRITE)
    client = get_client()
    client.add_ticket_link(ticket_id, source_ticket_number, link_type)
    return {
        "success": True,
        "ticket_id": ticket_id,
        "source_ticket_number": source_ticket_number,
        "link_type": link_type,
    }


@mcp.tool()
def remove_ticket_link(
    ticket_id: int,
    source_ticket_id: int,
    link_type: str = "normal",
) -> dict[str, Any]:
    """Remove a link between two tickets.

    Args:
        ticket_id: The ID of the target ticket
        source_ticket_id: The ID of the source ticket
        link_type: Link type ('normal', 'parent' or 'child')

    Returns:
        Success status.
    """
    check_access("remove_ticket_link", Permission.WRITE)
    client = get_client()
    client.remove_ticket_link(ticket_id, source_ticket_id, link_type)
    return {
        "success": True,
        "ticket_id": ticket_id,
        "source_ticket_id": source_ticket_id,
    }


# ==================== Mention Tools ====================

@mcp.tool()
def list_mentions(ticket_id: int | None = None) -> dict[str, Any]:
    """List mentions (ticket subscriptions) of the current user.

    Args:
        ticket_id: Optionally filter to a single ticket

    Returns:
        The list of mentions.
    """
    check_access("list_mentions", Permission.READ_ONLY)
    client = get_client()

    mentions = client.list_mentions(ticket_id=ticket_id)
    return {"mentions": mentions, "count": len(mentions)}


@mcp.tool()
def create_mention(ticket_id: int) -> dict[str, Any]:
    """Subscribe the current user to a ticket.

    Args:
        ticket_id: The ID of the ticket to subscribe to

    Returns:
        The created mention.
    """
    check_access("create_mention", Permission.WRITE)
    client = get_client()
    return client.create_mention(ticket_id)


@mcp.tool()
def delete_mention(mention_id: int) -> dict[str, Any]:
    """Remove a mention (unsubscribe from a ticket).

    Args:
        mention_id: The ID of the mention

    Returns:
        Success status.
    """
    check_access("delete_mention", Permission.WRITE)
    client = get_client()

    try:
        client.delete_mention(mention_id)
        return {"success": True, "message": f"Mention {mention_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Mention {mention_id} not found"}


# ==================== Shared Draft Tools ====================

@mcp.tool()
def get_shared_draft(ticket_id: int) -> dict[str, Any]:
    """Get the shared draft of a ticket.

    Args:
        ticket_id: The ID of the ticket

    Returns:
        The shared draft with article and ticket attributes.
    """
    check_access("get_shared_draft", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_shared_draft(ticket_id)
    except NotFoundError:
        return {"error": f"No shared draft on ticket {ticket_id}"}


@mcp.tool()
def create_shared_draft(
    ticket_id: int,
    new_article: dict[str, Any],
    ticket_attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a shared draft on a ticket.

    Args:
        ticket_id: The ID of the ticket
        new_article: Draft article fields (body, subject, type, internal, to, cc, ...)
        ticket_attributes: Draft ticket attribute changes
            (group_id, owner_id, priority_id, state_id)

    Returns:
        The created shared draft.
    """
    check_access("create_shared_draft", Permission.WRITE)
    client = get_client()
    return client.create_shared_draft(
        ticket_id, new_article=new_article, ticket_attributes=ticket_attributes
    )


@mcp.tool()
def update_shared_draft(
    ticket_id: int,
    new_article: dict[str, Any] | None = None,
    ticket_attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Update the shared draft of a ticket.

    Args:
        ticket_id: The ID of the ticket
        new_article: Changed draft article fields
        ticket_attributes: Changed draft ticket attributes

    Returns:
        The updated shared draft.
    """
    check_access("update_shared_draft", Permission.WRITE)
    client = get_client()
    return client.update_shared_draft(
        ticket_id, new_article=new_article, ticket_attributes=ticket_attributes
    )


@mcp.tool()
def delete_shared_draft(ticket_id: int) -> dict[str, Any]:
    """Delete the shared draft of a ticket.

    Args:
        ticket_id: The ID of the ticket

    Returns:
        Success status.
    """
    check_access("delete_shared_draft", Permission.WRITE)
    client = get_client()

    try:
        client.delete_shared_draft(ticket_id)
        return {"success": True, "message": f"Shared draft on ticket {ticket_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"No shared draft on ticket {ticket_id}"}


# ==================== Checklist Tools ====================

@mcp.tool()
def get_checklist(checklist_id: int) -> dict[str, Any]:
    """Get a checklist by ID.

    Args:
        checklist_id: The ID of the checklist

    Returns:
        The checklist with its items.
    """
    check_access("get_checklist", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_checklist(checklist_id)
    except NotFoundError:
        return {"error": f"Checklist {checklist_id} not found"}


@mcp.tool()
def create_checklist(ticket_id: int, template_id: int | None = None) -> dict[str, Any]:
    """Create a checklist on a ticket, optionally from a template.

    Args:
        ticket_id: The ID of the ticket
        template_id: Optional checklist template to instantiate

    Returns:
        The created checklist.
    """
    check_access("create_checklist", Permission.WRITE)
    client = get_client()
    return client.create_checklist(ticket_id, template_id=template_id)


@mcp.tool()
def update_checklist(
    checklist_id: int,
    name: str | None = None,
    sorted_item_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Update name or item order of a checklist.

    Args:
        checklist_id: The ID of the checklist
        name: New checklist name
        sorted_item_ids: Item IDs in the desired order

    Returns:
        The updated checklist.
    """
    check_access("update_checklist", Permission.WRITE)
    client = get_client()
    return client.update_checklist(checklist_id, name=name, sorted_item_ids=sorted_item_ids)


@mcp.tool()
def delete_checklist(checklist_id: int) -> dict[str, Any]:
    """Delete a checklist.

    Args:
        checklist_id: The ID of the checklist

    Returns:
        Success status.
    """
    check_access("delete_checklist", Permission.WRITE)
    client = get_client()

    try:
        client.delete_checklist(checklist_id)
        return {"success": True, "message": f"Checklist {checklist_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Checklist {checklist_id} not found"}


@mcp.tool()
def get_checklist_item(item_id: int) -> dict[str, Any]:
    """Get a checklist item by ID.

    Args:
        item_id: The ID of the checklist item

    Returns:
        The checklist item.
    """
    check_access("get_checklist_item", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_checklist_item(item_id)
    except NotFoundError:
        return {"error": f"Checklist item {item_id} not found"}


@mcp.tool()
def create_checklist_item(
    checklist_id: int,
    text: str,
    checked: bool = False,
) -> dict[str, Any]:
    """Create a checklist item.

    Args:
        checklist_id: The ID of the checklist
        text: The item text
        checked: Whether the item starts checked

    Returns:
        The created checklist item.
    """
    check_access("create_checklist_item", Permission.WRITE)
    client = get_client()
    return client.create_checklist_item(checklist_id, text=text, checked=checked)


@mcp.tool()
def update_checklist_item(
    item_id: int,
    text: str | None = None,
    checked: bool | None = None,
) -> dict[str, Any]:
    """Update a checklist item (text or checked state).

    Args:
        item_id: The ID of the checklist item
        text: New item text
        checked: New checked state

    Returns:
        The updated checklist item.
    """
    check_access("update_checklist_item", Permission.WRITE)
    client = get_client()
    return client.update_checklist_item(item_id, text=text, checked=checked)


@mcp.tool()
def delete_checklist_item(item_id: int) -> dict[str, Any]:
    """Delete a checklist item.

    Args:
        item_id: The ID of the checklist item

    Returns:
        Success status.
    """
    check_access("delete_checklist_item", Permission.WRITE)
    client = get_client()

    try:
        client.delete_checklist_item(item_id)
        return {"success": True, "message": f"Checklist item {item_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Checklist item {item_id} not found"}


@mcp.tool()
def list_checklist_templates() -> list[dict[str, Any]]:
    """List all checklist templates.

    Returns:
        All checklist templates with their items.
    """
    check_access("list_checklist_templates", Permission.READ_ONLY)
    client = get_client()
    return client.list_checklist_templates()


@mcp.tool()
def get_checklist_template(template_id: int) -> dict[str, Any]:
    """Get a checklist template by ID.

    Args:
        template_id: The ID of the checklist template

    Returns:
        The checklist template.
    """
    check_access("get_checklist_template", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_checklist_template(template_id)
    except NotFoundError:
        return {"error": f"Checklist template {template_id} not found"}


@mcp.tool()
def create_checklist_template(
    name: str,
    items: list[str],
    active: bool = True,
) -> dict[str, Any]:
    """Create a checklist template.

    Args:
        name: Template name
        items: Item texts of the template
        active: Whether the template is active

    Returns:
        The created checklist template.
    """
    check_access("create_checklist_template", Permission.WRITE)
    client = get_client()
    return client.create_checklist_template(name, items=items, active=active)


@mcp.tool()
def update_checklist_template(
    template_id: int,
    name: str | None = None,
    items: list[str] | None = None,
    active: bool | None = None,
) -> dict[str, Any]:
    """Update a checklist template.

    Args:
        template_id: The ID of the checklist template
        name: New template name
        items: New item texts
        active: New active state

    Returns:
        The updated checklist template.
    """
    check_access("update_checklist_template", Permission.WRITE)
    client = get_client()
    return client.update_checklist_template(
        template_id, name=name, items=items, active=active
    )


@mcp.tool()
def delete_checklist_template(template_id: int) -> dict[str, Any]:
    """Delete a checklist template.

    Args:
        template_id: The ID of the checklist template

    Returns:
        Success status.
    """
    check_access("delete_checklist_template", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_checklist_template(template_id)
        return {"success": True, "message": f"Checklist template {template_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Checklist template {template_id} not found"}


@mcp.tool()
def get_ticket_stats(
    group: str | None = None,
    max_scan_pages: int = 10,
) -> dict[str, Any]:
    """Get ticket statistics.

    Args:
        group: Filter by specific group (optional)
        max_scan_pages: Maximum pages to scan for large datasets

    Returns:
        Ticket statistics including counts by state, group, and priority.
    """
    check_access("get_ticket_stats", Permission.READ_ONLY)
    client = get_client()

    stats = client.get_ticket_stats(group=group, max_scan_pages=max_scan_pages)
    return stats.model_dump()


@mcp.tool()
def get_ticket_states() -> list[dict[str, Any]]:
    """Get all available ticket states.

    Returns:
        List of available ticket states with their properties.
    """
    check_access("get_ticket_states", Permission.READ_ONLY)
    client = get_client()
    return client.get_ticket_states()


@mcp.tool()
def get_priorities() -> list[dict[str, Any]]:
    """Get all available ticket priorities.

    Returns:
        List of available priority levels.
    """
    check_access("get_priorities", Permission.READ_ONLY)
    client = get_client()
    return client.get_priorities()


# ==================== User Tools ====================

@mcp.tool()
def get_user(user_id: int) -> dict[str, Any]:
    """Get a user by ID.

    Args:
        user_id: The ID of the user

    Returns:
        User details.
    """
    check_access("get_user", Permission.READ_ONLY)
    client = get_client()

    try:
        user = client.get_user(user_id)
        return user.model_dump()
    except NotFoundError:
        return {"error": f"User {user_id} not found"}


@mcp.tool()
def search_users(
    query: str | None = None,
    page: int = 1,
    per_page: int = 50,
) -> dict[str, Any]:
    """Search for users.

    Args:
        query: Search query (email, name, etc.)
        page: Page number
        per_page: Results per page (max 100)

    Returns:
        Search results with users.
    """
    check_access("search_users", Permission.READ_ONLY)
    client = get_client()

    result = client.search_users(
        query=query,
        page=page,
        per_page=min(per_page, 100),
    )

    return {
        "users": [u.model_dump() for u in result.items],
        "total_count": result.total_count,
        "page": page,
        "per_page": per_page,
    }


@mcp.tool()
def create_user(
    email: str | None = None,
    firstname: str | None = None,
    lastname: str | None = None,
    login: str | None = None,
    phone: str | None = None,
    mobile: str | None = None,
    organization: str | None = None,
    password: str | None = None,
    active: bool = True,
) -> dict[str, Any]:
    """Create a new user.

    Args:
        email: User's email address
        firstname: First name
        lastname: Last name
        login: Login username (defaults to email if not provided)
        phone: Phone number
        mobile: Mobile number
        organization: Organization name
        password: Initial password
        active: Whether the user is active

    Returns:
        The created user details.
    """
    check_access("create_user", Permission.WRITE)
    client = get_client()

    request = UserCreateRequest(
        email=email,
        firstname=firstname,
        lastname=lastname,
        login=login,
        phone=phone,
        mobile=mobile,
        organization=organization,
        password=password,
        active=active,
    )

    user = client.create_user(request)
    return user.model_dump()


@mcp.tool()
def update_user(
    user_id: int,
    login: str | None = None,
    firstname: str | None = None,
    lastname: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    mobile: str | None = None,
    organization: str | None = None,
    active: bool | None = None,
) -> dict[str, Any]:
    """Update a user.

    Args:
        user_id: The ID of the user to update
        login: New login name
        firstname: New first name
        lastname: New last name
        email: New email address
        phone: New phone number
        mobile: New mobile number
        organization: New organization name
        active: Whether the user is active

    Returns:
        The updated user details.
    """
    check_access("update_user", Permission.WRITE)
    client = get_client()

    updates = {
        k: v
        for k, v in {
            "login": login,
            "firstname": firstname,
            "lastname": lastname,
            "email": email,
            "phone": phone,
            "mobile": mobile,
            "organization": organization,
            "active": active,
        }.items()
        if v is not None
    }

    user = client.update_user(user_id, **updates)
    return user.model_dump()


@mcp.tool()
def delete_user(user_id: int) -> dict[str, Any]:
    """Delete a user.

    Args:
        user_id: The ID of the user to delete

    Returns:
        Success status.
    """
    check_access("delete_user", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_user(user_id)
        return {"success": True, "message": f"User {user_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"User {user_id} not found"}


@mcp.tool()
def get_current_user() -> dict[str, Any]:
    """Get the currently authenticated user.

    Returns:
        Current user details.
    """
    check_access("get_current_user", Permission.READ_ONLY)
    client = get_client()

    user = client.get_current_user()
    return user.model_dump()


@mcp.tool()
def list_users(page: int = 1, per_page: int = 50) -> dict[str, Any]:
    """List users with pagination.

    Args:
        page: Page number
        per_page: Results per page (max 100)

    Returns:
        The list of users.
    """
    check_access("list_users", Permission.READ_ONLY)
    client = get_client()

    users = client.list_users(page=page, per_page=min(per_page, 100))
    return {
        "users": [u.model_dump() for u in users],
        "count": len(users),
        "page": page,
        "per_page": per_page,
    }


@mcp.tool()
def create_data_privacy_task(
    deletable_id: int,
    deletable_type: str = "User",
) -> dict[str, Any]:
    """Start a data privacy deletion task (admin.data_privacy in Zammad).

    This is Zammad's recommended way to delete a user: it also removes the
    user's tickets and related data. This cannot be undone.

    Args:
        deletable_id: The ID of the object to delete
        deletable_type: The object type (currently 'User')

    Returns:
        The created data privacy task.
    """
    check_access("create_data_privacy_task", Permission.ADMIN)
    client = get_client()
    return client.create_data_privacy_task(deletable_id, deletable_type=deletable_type)


# ==================== Organization Tools ====================

@mcp.tool()
def get_organization(org_id: int) -> dict[str, Any]:
    """Get an organization by ID.

    Args:
        org_id: The ID of the organization

    Returns:
        Organization details.
    """
    check_access("get_organization", Permission.READ_ONLY)
    client = get_client()

    try:
        org = client.get_organization(org_id)
        return org.model_dump()
    except NotFoundError:
        return {"error": f"Organization {org_id} not found"}


@mcp.tool()
def search_organizations(
    query: str | None = None,
    page: int = 1,
    per_page: int = 50,
) -> dict[str, Any]:
    """Search for organizations.

    Args:
        query: Search query
        page: Page number
        per_page: Results per page (max 100)

    Returns:
        Search results with organizations.
    """
    check_access("search_organizations", Permission.READ_ONLY)
    client = get_client()

    result = client.search_organizations(
        query=query,
        page=page,
        per_page=min(per_page, 100),
    )

    return {
        "organizations": [o.model_dump() for o in result.items],
        "total_count": result.total_count,
        "page": page,
        "per_page": per_page,
    }


@mcp.tool()
def create_organization(
    name: str,
    shared: bool = True,
    note: str | None = None,
    domain: str | None = None,
    active: bool = True,
) -> dict[str, Any]:
    """Create a new organization.

    Args:
        name: Organization name
        shared: Whether tickets are shared within the organization
        note: Internal note about the organization
        domain: Email domain for automatic assignment
        active: Whether the organization is active

    Returns:
        The created organization details.
    """
    check_access("create_organization", Permission.WRITE)
    client = get_client()

    request = OrganizationCreateRequest(
        name=name,
        shared=shared,
        note=note,
        domain=domain,
        active=active,
    )

    org = client.create_organization(request)
    return org.model_dump()


@mcp.tool()
def update_organization(
    org_id: int,
    name: str | None = None,
    shared: bool | None = None,
    note: str | None = None,
    domain: str | None = None,
    active: bool | None = None,
) -> dict[str, Any]:
    """Update an organization.

    Args:
        org_id: The ID of the organization to update
        name: New organization name
        shared: Whether the organization is shared
        note: New note text
        domain: New domain
        active: Whether the organization is active

    Returns:
        The updated organization details.
    """
    check_access("update_organization", Permission.WRITE)
    client = get_client()

    updates = {
        k: v
        for k, v in {
            "name": name,
            "shared": shared,
            "note": note,
            "domain": domain,
            "active": active,
        }.items()
        if v is not None
    }

    org = client.update_organization(org_id, **updates)
    return org.model_dump()


@mcp.tool()
def delete_organization(org_id: int) -> dict[str, Any]:
    """Delete an organization.

    Args:
        org_id: The ID of the organization to delete

    Returns:
        Success status.
    """
    check_access("delete_organization", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_organization(org_id)
        return {"success": True, "message": f"Organization {org_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Organization {org_id} not found"}


@mcp.tool()
def list_organizations(page: int = 1, per_page: int = 50) -> dict[str, Any]:
    """List organizations with pagination.

    Args:
        page: Page number
        per_page: Results per page (max 100)

    Returns:
        The list of organizations.
    """
    check_access("list_organizations", Permission.READ_ONLY)
    client = get_client()

    orgs = client.list_organizations(page=page, per_page=min(per_page, 100))
    return {
        "organizations": [o.model_dump() for o in orgs],
        "count": len(orgs),
        "page": page,
        "per_page": per_page,
    }


# ==================== Group Tools ====================

@mcp.tool()
def get_group(group_id: int) -> dict[str, Any]:
    """Get a group by ID.

    Args:
        group_id: The ID of the group

    Returns:
        Group details.
    """
    check_access("get_group", Permission.READ_ONLY)
    client = get_client()

    try:
        group = client.get_group(group_id)
        return group.model_dump()
    except NotFoundError:
        return {"error": f"Group {group_id} not found"}


@mcp.tool()
def list_groups() -> dict[str, Any]:
    """List all groups.

    Returns:
        List of all groups.
    """
    check_access("list_groups", Permission.READ_ONLY)
    client = get_client()

    groups = client.list_groups()
    return {
        "groups": [g.model_dump() for g in groups],
        "count": len(groups),
    }


@mcp.tool()
def create_group(
    name: str,
    active: bool = True,
    note: str | None = None,
) -> dict[str, Any]:
    """Create a new group.

    Args:
        name: Group name
        active: Whether the group is active
        note: Internal note about the group

    Returns:
        The created group details.
    """
    check_access("create_group", Permission.WRITE)
    client = get_client()

    request = GroupCreateRequest(name=name, active=active, note=note)
    group = client.create_group(request)
    return group.model_dump()


@mcp.tool()
def update_group(
    group_id: int,
    name: str | None = None,
    active: bool | None = None,
    note: str | None = None,
    assignment_timeout: int | None = None,
    follow_up_possible: str | None = None,
    follow_up_assignment: bool | None = None,
) -> dict[str, Any]:
    """Update a group.

    Args:
        group_id: The ID of the group to update
        name: New group name (use '::' for subgroups, e.g. 'Sales::Europe')
        active: Whether the group is active
        note: New note text
        assignment_timeout: Assignment timeout in minutes
        follow_up_possible: Follow-up behaviour ('yes' or 'new_ticket')
        follow_up_assignment: Whether follow-ups reassign to the last owner

    Returns:
        The updated group details.
    """
    check_access("update_group", Permission.WRITE)
    client = get_client()

    updates = {
        k: v
        for k, v in {
            "name": name,
            "active": active,
            "note": note,
            "assignment_timeout": assignment_timeout,
            "follow_up_possible": follow_up_possible,
            "follow_up_assignment": follow_up_assignment,
        }.items()
        if v is not None
    }

    group = client.update_group(group_id, **updates)
    return group.model_dump()


@mcp.tool()
def delete_group(group_id: int) -> dict[str, Any]:
    """Delete a group (only possible if nothing references it).

    Args:
        group_id: The ID of the group to delete

    Returns:
        Success status.
    """
    check_access("delete_group", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_group(group_id)
        return {"success": True, "message": f"Group {group_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Group {group_id} not found"}


# ==================== Role Tools ====================

@mcp.tool()
def list_roles() -> list[dict[str, Any]]:
    """List all roles (admin.role permission in Zammad).

    Returns:
        All roles with their permissions.
    """
    check_access("list_roles", Permission.READ_ONLY)
    client = get_client()
    return client.list_roles()


@mcp.tool()
def get_role(role_id: int) -> dict[str, Any]:
    """Get a role by ID (admin.role permission in Zammad).

    Args:
        role_id: The ID of the role

    Returns:
        The role details.
    """
    check_access("get_role", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_role(role_id)
    except NotFoundError:
        return {"error": f"Role {role_id} not found"}


@mcp.tool()
def create_role(
    name: str,
    permission_ids: list[int] | None = None,
    group_ids: dict[str, list[str]] | None = None,
    default_at_signup: bool = False,
    active: bool = True,
    note: str | None = None,
) -> dict[str, Any]:
    """Create a role (admin.role permission in Zammad).

    Args:
        name: Role name
        permission_ids: IDs of the permissions to grant
        group_ids: Group access map, e.g. {"1": ["full"]}
        default_at_signup: Whether new users get this role automatically
        active: Whether the role is active
        note: Internal note

    Returns:
        The created role.
    """
    check_access("create_role", Permission.ADMIN)
    client = get_client()

    data: dict[str, Any] = {
        "name": name,
        "default_at_signup": default_at_signup,
        "active": active,
    }
    if permission_ids is not None:
        data["permission_ids"] = permission_ids
    if group_ids is not None:
        data["group_ids"] = group_ids
    if note is not None:
        data["note"] = note

    return client.create_role(data)


@mcp.tool()
def update_role(
    role_id: int,
    name: str | None = None,
    permission_ids: list[int] | None = None,
    group_ids: dict[str, list[str]] | None = None,
    default_at_signup: bool | None = None,
    active: bool | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Update a role (admin.role permission in Zammad).

    Args:
        role_id: The ID of the role to update
        name: New role name
        permission_ids: New permission IDs
        group_ids: New group access map
        default_at_signup: Whether new users get this role automatically
        active: Whether the role is active
        note: New internal note

    Returns:
        The updated role.
    """
    check_access("update_role", Permission.ADMIN)
    client = get_client()

    data = {
        k: v
        for k, v in {
            "name": name,
            "permission_ids": permission_ids,
            "group_ids": group_ids,
            "default_at_signup": default_at_signup,
            "active": active,
            "note": note,
        }.items()
        if v is not None
    }

    return client.update_role(role_id, data)


# ==================== State and Priority Administration ====================

@mcp.tool()
def get_ticket_state(state_id: int) -> dict[str, Any]:
    """Get a single ticket state by ID.

    Args:
        state_id: The ID of the ticket state

    Returns:
        The ticket state details.
    """
    check_access("get_ticket_state", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_ticket_state(state_id)
    except NotFoundError:
        return {"error": f"Ticket state {state_id} not found"}


@mcp.tool()
def create_ticket_state(
    name: str,
    state_type_id: int,
    ignore_escalation: bool = False,
    active: bool = True,
    note: str | None = None,
) -> dict[str, Any]:
    """Create a ticket state (admin.object permission in Zammad).

    Args:
        name: State name
        state_type_id: The state type ID (see get_ticket_states)
        ignore_escalation: Whether escalations are ignored in this state
        active: Whether the state is active
        note: Internal note

    Returns:
        The created ticket state.
    """
    check_access("create_ticket_state", Permission.ADMIN)
    client = get_client()

    data: dict[str, Any] = {
        "name": name,
        "state_type_id": state_type_id,
        "ignore_escalation": ignore_escalation,
        "active": active,
    }
    if note is not None:
        data["note"] = note

    return client.create_ticket_state(data)


@mcp.tool()
def update_ticket_state(
    state_id: int,
    name: str | None = None,
    ignore_escalation: bool | None = None,
    active: bool | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Update a ticket state (admin.object permission in Zammad).

    Args:
        state_id: The ID of the ticket state
        name: New state name
        ignore_escalation: Whether escalations are ignored in this state
        active: Whether the state is active
        note: New internal note

    Returns:
        The updated ticket state.
    """
    check_access("update_ticket_state", Permission.ADMIN)
    client = get_client()

    data = {
        k: v
        for k, v in {
            "name": name,
            "ignore_escalation": ignore_escalation,
            "active": active,
            "note": note,
        }.items()
        if v is not None
    }

    return client.update_ticket_state(state_id, data)


@mcp.tool()
def delete_ticket_state(state_id: int) -> dict[str, Any]:
    """Delete a ticket state (admin.object, only possible without references).

    Args:
        state_id: The ID of the ticket state

    Returns:
        Success status.
    """
    check_access("delete_ticket_state", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_ticket_state(state_id)
        return {"success": True, "message": f"Ticket state {state_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Ticket state {state_id} not found"}


@mcp.tool()
def get_priority(priority_id: int) -> dict[str, Any]:
    """Get a single ticket priority by ID.

    Args:
        priority_id: The ID of the priority

    Returns:
        The priority details.
    """
    check_access("get_priority", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_priority(priority_id)
    except NotFoundError:
        return {"error": f"Priority {priority_id} not found"}


@mcp.tool()
def create_priority(
    name: str,
    default_create: bool = False,
    ui_icon: str | None = None,
    ui_color: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Create a ticket priority (admin.object permission in Zammad).

    Args:
        name: Priority name (e.g. '4 very high')
        default_create: Whether this is the default priority for new tickets
        ui_icon: Icon name shown in the UI
        ui_color: Color shown in the UI (e.g. 'high-priority')
        note: Internal note

    Returns:
        The created priority.
    """
    check_access("create_priority", Permission.ADMIN)
    client = get_client()

    data: dict[str, Any] = {"name": name, "default_create": default_create}
    if ui_icon is not None:
        data["ui_icon"] = ui_icon
    if ui_color is not None:
        data["ui_color"] = ui_color
    if note is not None:
        data["note"] = note

    return client.create_priority(data)


@mcp.tool()
def update_priority(
    priority_id: int,
    name: str | None = None,
    default_create: bool | None = None,
    ui_icon: str | None = None,
    ui_color: str | None = None,
    note: str | None = None,
    active: bool | None = None,
) -> dict[str, Any]:
    """Update a ticket priority (admin.object permission in Zammad).

    Args:
        priority_id: The ID of the priority
        name: New priority name
        default_create: Whether this is the default priority for new tickets
        ui_icon: New UI icon
        ui_color: New UI color
        note: New internal note
        active: Whether the priority is active

    Returns:
        The updated priority.
    """
    check_access("update_priority", Permission.ADMIN)
    client = get_client()

    data = {
        k: v
        for k, v in {
            "name": name,
            "default_create": default_create,
            "ui_icon": ui_icon,
            "ui_color": ui_color,
            "note": note,
            "active": active,
        }.items()
        if v is not None
    }

    return client.update_priority(priority_id, data)


@mcp.tool()
def delete_priority(priority_id: int) -> dict[str, Any]:
    """Delete a ticket priority (admin.object, only possible without references).

    Args:
        priority_id: The ID of the priority

    Returns:
        Success status.
    """
    check_access("delete_priority", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_priority(priority_id)
        return {"success": True, "message": f"Priority {priority_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Priority {priority_id} not found"}


# ==================== Online Notification Tools ====================

@mcp.tool()
def list_online_notifications() -> dict[str, Any]:
    """List online notifications of the current user.

    Returns:
        The list of notifications.
    """
    check_access("list_online_notifications", Permission.READ_ONLY)
    client = get_client()

    notifications = client.list_online_notifications()
    return {"notifications": notifications, "count": len(notifications)}


@mcp.tool()
def get_online_notification(notification_id: int) -> dict[str, Any]:
    """Get a single online notification.

    Args:
        notification_id: The ID of the notification

    Returns:
        The notification details.
    """
    check_access("get_online_notification", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_online_notification(notification_id)
    except NotFoundError:
        return {"error": f"Notification {notification_id} not found"}


@mcp.tool()
def mark_online_notification_seen(notification_id: int) -> dict[str, Any]:
    """Mark an online notification as seen.

    Args:
        notification_id: The ID of the notification

    Returns:
        The updated notification.
    """
    check_access("mark_online_notification_seen", Permission.WRITE)
    client = get_client()
    return client.mark_online_notification_seen(notification_id)


@mcp.tool()
def mark_all_online_notifications_read() -> dict[str, Any]:
    """Mark all online notifications of the current user as read.

    Returns:
        Success status.
    """
    check_access("mark_all_online_notifications_read", Permission.WRITE)
    client = get_client()
    client.mark_all_online_notifications_read()
    return {"success": True, "message": "All notifications marked as read"}


@mcp.tool()
def delete_online_notification(notification_id: int) -> dict[str, Any]:
    """Delete an online notification.

    Args:
        notification_id: The ID of the notification

    Returns:
        Success status.
    """
    check_access("delete_online_notification", Permission.WRITE)
    client = get_client()

    try:
        client.delete_online_notification(notification_id)
        return {"success": True, "message": f"Notification {notification_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Notification {notification_id} not found"}


# ==================== Object Attribute Tools ====================

@mcp.tool()
def list_object_attributes() -> list[dict[str, Any]]:
    """List all object manager attributes (admin.object permission in Zammad).

    Returns:
        All object manager attributes.
    """
    check_access("list_object_attributes", Permission.READ_ONLY)
    client = get_client()
    return client.list_object_attributes()


@mcp.tool()
def get_object_attribute(attribute_id: int) -> dict[str, Any]:
    """Get an object manager attribute by ID (admin.object permission in Zammad).

    Args:
        attribute_id: The ID of the attribute

    Returns:
        The attribute details.
    """
    check_access("get_object_attribute", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_object_attribute(attribute_id)
    except NotFoundError:
        return {"error": f"Object attribute {attribute_id} not found"}


@mcp.tool()
def create_object_attribute(data: dict[str, Any]) -> dict[str, Any]:
    """Create an object manager attribute (admin.object permission in Zammad).

    Requires a following call of execute_object_migrations to take effect.

    Args:
        data: Attribute definition as documented by Zammad
            (name, object, display, data_type, data_option, screens, ...)

    Returns:
        The created attribute.
    """
    check_access("create_object_attribute", Permission.ADMIN)
    client = get_client()
    return client.create_object_attribute(data)


@mcp.tool()
def update_object_attribute(attribute_id: int, data: dict[str, Any]) -> dict[str, Any]:
    """Update an object manager attribute (admin.object permission in Zammad).

    Requires a following call of execute_object_migrations to take effect.

    Args:
        attribute_id: The ID of the attribute
        data: Changed attribute fields as documented by Zammad

    Returns:
        The updated attribute.
    """
    check_access("update_object_attribute", Permission.ADMIN)
    client = get_client()
    return client.update_object_attribute(attribute_id, data)


@mcp.tool()
def execute_object_migrations() -> dict[str, Any]:
    """Apply pending object manager attribute changes (admin.object in Zammad).

    Note: Zammad may require a restart afterwards.

    Returns:
        The migration result.
    """
    check_access("execute_object_migrations", Permission.ADMIN)
    client = get_client()
    return client.execute_object_migrations()


# ==================== SLA Tools ====================

@mcp.tool()
def list_slas() -> list[dict[str, Any]]:
    """List all SLAs (admin.sla permission in Zammad).

    Returns:
        All SLA configurations.
    """
    check_access("list_slas", Permission.READ_ONLY)
    client = get_client()
    return client.list_slas()


@mcp.tool()
def get_sla(sla_id: int) -> dict[str, Any]:
    """Get an SLA by ID (admin.sla permission in Zammad).

    Args:
        sla_id: The ID of the SLA

    Returns:
        The SLA details.
    """
    check_access("get_sla", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_sla(sla_id)
    except NotFoundError:
        return {"error": f"SLA {sla_id} not found"}


@mcp.tool()
def create_sla(data: dict[str, Any]) -> dict[str, Any]:
    """Create an SLA (admin.sla permission in Zammad).

    Args:
        data: SLA definition as documented by Zammad (name,
            first_response_time, response_time, update_time, solution_time,
            condition, calendar_id)

    Returns:
        The created SLA.
    """
    check_access("create_sla", Permission.ADMIN)
    client = get_client()
    return client.create_sla(data)


@mcp.tool()
def update_sla(sla_id: int, data: dict[str, Any]) -> dict[str, Any]:
    """Update an SLA (admin.sla permission in Zammad).

    Args:
        sla_id: The ID of the SLA
        data: Changed SLA fields as documented by Zammad

    Returns:
        The updated SLA.
    """
    check_access("update_sla", Permission.ADMIN)
    client = get_client()
    return client.update_sla(sla_id, data)


@mcp.tool()
def delete_sla(sla_id: int) -> dict[str, Any]:
    """Delete an SLA (admin.sla permission in Zammad).

    Args:
        sla_id: The ID of the SLA

    Returns:
        Success status.
    """
    check_access("delete_sla", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_sla(sla_id)
        return {"success": True, "message": f"SLA {sla_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"SLA {sla_id} not found"}


# ==================== Calendar Tools ====================

@mcp.tool()
def list_calendars() -> list[dict[str, Any]]:
    """List all calendars (admin.calendar permission in Zammad).

    Returns:
        All calendar configurations.
    """
    check_access("list_calendars", Permission.READ_ONLY)
    client = get_client()
    return client.list_calendars()


@mcp.tool()
def get_calendar(calendar_id: int) -> dict[str, Any]:
    """Get a calendar by ID (admin.calendar permission in Zammad).

    Args:
        calendar_id: The ID of the calendar

    Returns:
        The calendar details.
    """
    check_access("get_calendar", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_calendar(calendar_id)
    except NotFoundError:
        return {"error": f"Calendar {calendar_id} not found"}


@mcp.tool()
def create_calendar(data: dict[str, Any]) -> dict[str, Any]:
    """Create a calendar (admin.calendar permission in Zammad).

    Args:
        data: Calendar definition as documented by Zammad (name, timezone,
            business_hours, ical_url, public_holidays, note)

    Returns:
        The created calendar.
    """
    check_access("create_calendar", Permission.ADMIN)
    client = get_client()
    return client.create_calendar(data)


@mcp.tool()
def update_calendar(calendar_id: int, data: dict[str, Any]) -> dict[str, Any]:
    """Update a calendar (admin.calendar permission in Zammad).

    Args:
        calendar_id: The ID of the calendar
        data: Changed calendar fields as documented by Zammad

    Returns:
        The updated calendar.
    """
    check_access("update_calendar", Permission.ADMIN)
    client = get_client()
    return client.update_calendar(calendar_id, data)


@mcp.tool()
def delete_calendar(calendar_id: int) -> dict[str, Any]:
    """Delete a calendar (admin.calendar permission in Zammad).

    Args:
        calendar_id: The ID of the calendar

    Returns:
        Success status.
    """
    check_access("delete_calendar", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_calendar(calendar_id)
        return {"success": True, "message": f"Calendar {calendar_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Calendar {calendar_id} not found"}


# ==================== User Access Token Tools ====================

@mcp.tool()
def list_access_tokens() -> dict[str, Any]:
    """List access tokens of the current user (user_preferences.access_token).

    Returns:
        The tokens and available permissions.
    """
    check_access("list_access_tokens", Permission.READ_ONLY)
    client = get_client()
    return client.list_access_tokens()


@mcp.tool()
def create_access_token(
    name: str,
    permissions: list[str],
    expires_at: str | None = None,
) -> dict[str, Any]:
    """Create an API access token for the current user.

    The token value is only returned once by Zammad; store it safely.

    Args:
        name: Token label
        permissions: Permissions to grant (e.g. ['ticket.agent'])
        expires_at: Optional expiry date (ISO format)

    Returns:
        The created token (including the one-time token value).
    """
    check_access("create_access_token", Permission.ADMIN)
    client = get_client()
    return client.create_access_token(name, permissions, expires_at=expires_at)


@mcp.tool()
def delete_access_token(token_id: int) -> dict[str, Any]:
    """Delete an access token of the current user.

    Args:
        token_id: The ID of the token

    Returns:
        Success status.
    """
    check_access("delete_access_token", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_access_token(token_id)
        return {"success": True, "message": f"Access token {token_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Access token {token_id} not found"}


# ==================== Knowledge Base Tools ====================

@mcp.tool()
def list_knowledge_bases() -> dict[str, Any]:
    """Load all knowledge base data (bases, locales, categories, answers).

    Returns:
        The knowledge base assets as returned by Zammad.
    """
    check_access("list_knowledge_bases", Permission.READ_ONLY)
    client = get_client()
    return client.kb_init()


@mcp.tool()
def get_kb_answer(
    kb_id: int,
    answer_id: int,
    include_contents: int | None = None,
) -> dict[str, Any]:
    """Get a knowledge base answer.

    Args:
        kb_id: The ID of the knowledge base
        answer_id: The ID of the answer
        include_contents: Translation ID whose body content should be included

    Returns:
        The answer with its assets.
    """
    check_access("get_kb_answer", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_kb_answer(kb_id, answer_id, include_contents=include_contents)
    except NotFoundError:
        return {"error": f"Knowledge base answer {answer_id} not found"}


@mcp.tool()
def create_kb_answer(
    kb_id: int,
    category_id: int,
    title: str,
    body: str,
    kb_locale_id: int,
) -> dict[str, Any]:
    """Create a knowledge base answer (knowledge_base.editor in Zammad).

    Args:
        kb_id: The ID of the knowledge base
        category_id: The category to place the answer in
        title: Answer title
        body: Answer body (HTML allowed)
        kb_locale_id: The knowledge base locale ID for the translation

    Returns:
        The created answer.
    """
    check_access("create_kb_answer", Permission.WRITE)
    client = get_client()

    data = {
        "category_id": category_id,
        "translations_attributes": [
            {
                "title": title,
                "kb_locale_id": kb_locale_id,
                "content_attributes": {"body": body},
            }
        ],
    }
    return client.create_kb_answer(kb_id, data)


@mcp.tool()
def update_kb_answer(kb_id: int, answer_id: int, data: dict[str, Any]) -> dict[str, Any]:
    """Update a knowledge base answer (knowledge_base.editor in Zammad).

    Args:
        kb_id: The ID of the knowledge base
        answer_id: The ID of the answer
        data: Changed fields as documented by Zammad (category_id,
            translations_attributes with translation IDs)

    Returns:
        The updated answer.
    """
    check_access("update_kb_answer", Permission.WRITE)
    client = get_client()
    return client.update_kb_answer(kb_id, answer_id, data)


@mcp.tool()
def delete_kb_answer(kb_id: int, answer_id: int) -> dict[str, Any]:
    """Delete a knowledge base answer (knowledge_base.editor in Zammad).

    Args:
        kb_id: The ID of the knowledge base
        answer_id: The ID of the answer

    Returns:
        Success status.
    """
    check_access("delete_kb_answer", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_kb_answer(kb_id, answer_id)
        return {"success": True, "message": f"Knowledge base answer {answer_id} deleted"}
    except NotFoundError:
        return {"success": False, "error": f"Knowledge base answer {answer_id} not found"}


@mcp.tool()
def set_kb_answer_state(kb_id: int, answer_id: int, state: str) -> dict[str, Any]:
    """Change the publication state of a knowledge base answer.

    Args:
        kb_id: The ID of the knowledge base
        answer_id: The ID of the answer
        state: One of 'internal', 'publish', 'archive', 'unarchive'

    Returns:
        The updated answer.
    """
    check_access("set_kb_answer_state", Permission.WRITE)
    client = get_client()
    return client.set_kb_answer_state(kb_id, answer_id, state)


@mcp.tool()
def get_kb_category(kb_id: int, category_id: int) -> dict[str, Any]:
    """Get a knowledge base category.

    Args:
        kb_id: The ID of the knowledge base
        category_id: The ID of the category

    Returns:
        The category with its assets.
    """
    check_access("get_kb_category", Permission.READ_ONLY)
    client = get_client()

    try:
        return client.get_kb_category(kb_id, category_id)
    except NotFoundError:
        return {"error": f"Knowledge base category {category_id} not found"}


@mcp.tool()
def create_kb_category(
    kb_id: int,
    title: str,
    kb_locale_id: int,
    parent_id: int | None = None,
    category_icon: str = "f115",
) -> dict[str, Any]:
    """Create a knowledge base category (knowledge_base.editor in Zammad).

    Args:
        kb_id: The ID of the knowledge base
        title: Category title
        kb_locale_id: The knowledge base locale ID for the translation
        parent_id: Optional parent category for subcategories
        category_icon: Icon code shown in the UI

    Returns:
        The created category.
    """
    check_access("create_kb_category", Permission.WRITE)
    client = get_client()

    data: dict[str, Any] = {
        "category_icon": category_icon,
        "parent_id": parent_id,
        "translations_attributes": [
            {"title": title, "kb_locale_id": kb_locale_id}
        ],
    }
    return client.create_kb_category(kb_id, data)


@mcp.tool()
def update_kb_category(
    kb_id: int, category_id: int, data: dict[str, Any]
) -> dict[str, Any]:
    """Update a knowledge base category (knowledge_base.editor in Zammad).

    Args:
        kb_id: The ID of the knowledge base
        category_id: The ID of the category
        data: Changed fields as documented by Zammad (category_icon,
            parent_id, translations_attributes with translation IDs)

    Returns:
        The updated category.
    """
    check_access("update_kb_category", Permission.WRITE)
    client = get_client()
    return client.update_kb_category(kb_id, category_id, data)


@mcp.tool()
def delete_kb_category(kb_id: int, category_id: int) -> dict[str, Any]:
    """Delete a knowledge base category (knowledge_base.editor in Zammad).

    Args:
        kb_id: The ID of the knowledge base
        category_id: The ID of the category

    Returns:
        Success status.
    """
    check_access("delete_kb_category", Permission.ADMIN)
    client = get_client()

    try:
        client.delete_kb_category(kb_id, category_id)
        return {"success": True, "message": f"Knowledge base category {category_id} deleted"}
    except NotFoundError:
        return {
            "success": False,
            "error": f"Knowledge base category {category_id} not found",
        }


# ==================== Resources ====================

@mcp.resource("zammad://ticket/{ticket_id}")
def get_ticket_resource(ticket_id: str) -> str:
    """Get ticket details as a formatted resource."""
    check_access("get_ticket", Permission.READ_ONLY)
    client = get_client()

    try:
        ticket = client.get_ticket(int(ticket_id), include_articles=True)

        lines = [
            f"# Ticket #{ticket.number or ticket.id}: {ticket.title}",
            "",
            f"**State:** {ticket.get_state_name() or 'Unknown'}",
            f"**Priority:** {ticket.get_priority_name() or 'Unknown'}",
            f"**Group:** {ticket.get_group_name() or 'Unknown'}",
            f"**Created:** {ticket.created_at}",
            "",
            "## Articles",
            "",
        ]

        if ticket.articles:
            for article in ticket.articles:
                lines.extend([
                    f"### {article.subject or 'No subject'} ({article.type or 'unknown'})",
                    f"*From: {article.from_address or 'Unknown'} | Internal: {article.internal}*",
                    "",
                    article.body or "No content",
                    "",
                    "---",
                    "",
                ])
        else:
            lines.append("No articles available.")

        return "\n".join(lines)
    except NotFoundError:
        return f"Ticket {ticket_id} not found."


@mcp.resource("zammad://user/{user_id}")
def get_user_resource(user_id: str) -> str:
    """Get user details as a formatted resource."""
    check_access("get_user", Permission.READ_ONLY)
    client = get_client()

    try:
        user = client.get_user(int(user_id))

        return f"""# User: {user.get_full_name()}

**Email:** {user.email or 'N/A'}
**Login:** {user.login or 'N/A'}
**Phone:** {user.phone or 'N/A'}
**Mobile:** {user.mobile or 'N/A'}
**Active:** {user.active}
**Created:** {user.created_at}
"""
    except NotFoundError:
        return f"User {user_id} not found."


@mcp.resource("zammad://config/states")
def get_states_resource() -> str:
    """Get available ticket states as a resource."""
    check_access("get_ticket_states", Permission.READ_ONLY)
    client = get_client()

    states = client.get_ticket_states()

    lines = ["# Available Ticket States", ""]
    for state in states:
        name = state.get("name", "Unknown")
        state_type = state.get("stateType", state.get("state_type", "Unknown"))
        lines.append(f"- **{name}** (Type: {state_type})")

    return "\n".join(lines)


# ==================== Prompts ====================

@mcp.prompt()
def ticket_summary_prompt(ticket_id: str) -> str:
    """Generate a summary of a ticket."""
    return f"""Please analyze ticket #{ticket_id} and provide a comprehensive summary including:

1. What is the main issue or request?
2. What is the current status?
3. What actions have been taken so far?
4. Who are the key participants?
5. What are the next steps or recommendations?

Use the available tools to fetch the ticket details and articles."""


@mcp.prompt()
def customer_communication_prompt(
    ticket_id: str,
    tone: str = "professional",
) -> str:
    """Generate a customer communication draft."""
    return f"""Draft a {tone} response for ticket #{ticket_id}.

Please:
1. Review the ticket history and understand the context
2. Address all customer questions or concerns
3. Provide clear next steps or resolution
4. Maintain a {tone} tone throughout

Use the ticket tools to gather information before drafting the response."""


@mcp.prompt()
def escalation_analysis_prompt(ticket_id: str) -> str:
    """Analyze if a ticket needs escalation."""
    return f"""Analyze ticket #{ticket_id} for escalation potential:

1. How long has the ticket been open?
2. How many interactions have occurred?
3. Is the customer showing signs of frustration?
4. Does this issue require specialized expertise?
5. What is the business impact?

Provide a recommendation on whether to escalate, to whom, and why."""


# ==================== Main Entry Point ====================

def main() -> None:
    """Run the MCP server."""

    # Configure logging
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    logger.info("starting_mcp_server")
    mcp.run()


if __name__ == "__main__":
    main()
