"""Zammad API client wrapper with enhanced functionality."""

from __future__ import annotations

import os
import uuid
from typing import Any, cast

import httpx
import structlog
from cachetools import TTLCache

from zammad_mcp_server.models import (
    Article,
    ArticleCreateRequest,
    Group,
    GroupCreateRequest,
    Organization,
    OrganizationCreateRequest,
    SearchResult,
    Ticket,
    TicketCreateRequest,
    TicketStats,
    TicketUpdateRequest,
    User,
    UserCreateRequest,
)

logger = structlog.get_logger()


class ZammadClientError(Exception):
    """Base exception for Zammad client errors."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AuthenticationError(ZammadClientError):
    """Authentication failed."""

    pass


class NotFoundError(ZammadClientError):
    """Resource not found."""

    pass


class ZammadClient:
    """Enhanced Zammad API client."""

    def __init__(
        self,
        url: str | None = None,
        http_token: str | None = None,
        oauth2_token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 30.0,
        cache_ttl: int = 300,
        max_cache_size: int = 1000,
    ) -> None:
        """Initialize the Zammad client.

        Args:
            url: Zammad instance URL
            http_token: API token for authentication
            oauth2_token: OAuth2 token for authentication
            username: Username for basic auth
            password: Password for basic auth
            timeout: Request timeout in seconds
            cache_ttl: Cache time-to-live in seconds
            max_cache_size: Maximum cache entries
        """
        self.url = (url or os.getenv("ZAMMAD_URL") or "").rstrip("/")
        self.http_token = http_token or os.getenv("ZAMMAD_HTTP_TOKEN")
        self.oauth2_token = oauth2_token or os.getenv("ZAMMAD_OAUTH2_TOKEN")
        self.username = username or os.getenv("ZAMMAD_USERNAME")
        self.password = password or os.getenv("ZAMMAD_PASSWORD")
        self.timeout = timeout

        # Caches for static data
        self._groups_cache: TTLCache[int, Group] = TTLCache(
            maxsize=max_cache_size, ttl=cache_ttl
        )
        self._states_cache: TTLCache[str, list[dict[str, Any]]] = TTLCache(
            maxsize=100, ttl=cache_ttl
        )
        self._priorities_cache: TTLCache[str, list[dict[str, Any]]] = TTLCache(
            maxsize=100, ttl=cache_ttl
        )

        if not self.url:
            raise ValueError("Zammad URL is required")

        self._client: httpx.Client | None = None
        self._setup_client()

        logger.info(
            "zammad_client_initialized",
            url=self.url,
            auth_method=self._get_auth_method(),
        )

    def _get_auth_method(self) -> str:
        """Determine the authentication method being used."""
        if self.http_token:
            return "http_token"
        if self.oauth2_token:
            return "oauth2"
        if self.username and self.password:
            return "basic_auth"
        return "none"

    def _setup_client(self) -> None:
        """Set up the HTTP client with authentication."""
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        # Authentication priority: HTTP Token > OAuth2 > Basic Auth
        if self.http_token:
            headers["Authorization"] = f"Token token={self.http_token}"
        elif self.oauth2_token:
            headers["Authorization"] = f"Bearer {self.oauth2_token}"

        auth: tuple[str, str] | None = None
        if self.username and self.password and not self.http_token and not self.oauth2_token:
            auth = (self.username, self.password)

        self._client = httpx.Client(
            base_url=self.url,
            headers=headers,
            auth=auth,
            timeout=self.timeout,
        )

    def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> dict[str, Any] | list[dict[str, Any]]:
        """Make an HTTP request to the Zammad API."""
        response = self._raw_request(method, path, **kwargs)

        if response.status_code == 204 or not response.content:
            return {}

        return cast("dict[str, Any] | list[dict[str, Any]]", response.json())

    def _raw_request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> httpx.Response:
        """Make an HTTP request and return the raw response."""
        if not self._client:
            raise RuntimeError("Client not initialized")

        url = f"/api/v1{path}"

        try:
            response = self._client.request(method, url, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401:
                raise AuthenticationError("Authentication failed", 401) from e
            if e.response.status_code == 404:
                raise NotFoundError(f"Resource not found: {path}", 404) from e
            raise ZammadClientError(
                f"HTTP error {e.response.status_code}: {e.response.text}",
                e.response.status_code,
            ) from e
        except httpx.RequestError as e:
            raise ZammadClientError(f"Request failed: {e}") from e

    def health_check(self) -> dict[str, Any]:
        """Check if the Zammad server is accessible."""
        try:
            result = self._request("GET", "/ping")
            return {"status": "healthy", "response": result}
        except Exception as e:
            return {"status": "unhealthy", "error": str(e)}

    def get_server_info(self) -> dict[str, Any]:
        """Get Zammad server information."""
        return self._request("GET", "/system/")  # type: ignore

    # Ticket operations

    def get_ticket(
        self,
        ticket_id: int,
        include_articles: bool = False,
        expand: bool = True,
    ) -> Ticket:
        """Get a single ticket by ID."""
        params: dict[str, str] = {}
        if expand:
            params["expand"] = "true"

        result = self._request("GET", f"/tickets/{ticket_id}", params=params)
        ticket_data: dict[str, Any] = result  # type: ignore

        if include_articles:
            articles = self.get_ticket_articles(ticket_id)
            ticket_data["articles"] = [a.model_dump() for a in articles]

        return Ticket.model_validate(ticket_data)

    def search_tickets(
        self,
        query: str | None = None,
        state: str | None = None,
        priority: str | None = None,
        group: str | None = None,
        owner: str | None = None,
        customer: str | None = None,
        page: int = 1,
        per_page: int = 100,
        expand: bool = True,
    ) -> SearchResult:
        """Search for tickets with various filters."""
        filters = []
        if query:
            filters.append(query)
        if state:
            filters.append(f"state.name:{state}")
        if priority:
            filters.append(f"priority.name:{priority}")
        if group:
            filters.append(f"group.name:{group}")
        if owner:
            filters.append(f"owner.email:{owner}")
        if customer:
            filters.append(f"customer.email:{customer}")

        search_query = " AND ".join(filters) if filters else "*"

        params: dict[str, str | int] = {
            "query": search_query,
            "page": page,
            "per_page": per_page,
        }
        if expand:
            params["expand"] = "true"

        result = self._request("GET", "/tickets/search", params=params)

        # Parse search results
        if isinstance(result, dict):
            tickets_data = result.get("tickets", [])
            total_count = result.get("tickets_count", len(tickets_data))
        else:
            tickets_data = result
            total_count = len(tickets_data)

        tickets = [Ticket.model_validate(t) for t in tickets_data]

        return SearchResult(
            items=tickets,
            total_count=total_count,
            page=page,
            per_page=per_page,
            total_pages=(total_count + per_page - 1) // per_page,
        )

    def validate_state(self, name: str) -> str:
        """Check a state name against the installation.

        An installation may define any number of own states. Validating
        against a fixed enum makes half of them unreachable, so the check
        runs against ``/api/v1/ticket_states``.

        Raises:
            ValueError: if no active state carries that name. The message
                lists the valid names, since a silent fallback would leave
                the caller believing the state had been set.
        """
        known = [s.get("name") for s in self.get_ticket_states() if s.get("active")]
        if name in known:
            return name
        raise ValueError(
            f"Unknown ticket state {name!r}. This installation has: "
            + ", ".join(sorted(n for n in known if n))
        )

    def validate_priority(self, name: str) -> str:
        """Check a priority name against the installation.

        Raises:
            ValueError: if no active priority carries that name.
        """
        known = [p.get("name") for p in self.get_priorities() if p.get("active")]
        if name in known:
            return name
        raise ValueError(
            f"Unknown ticket priority {name!r}. This installation has: "
            + ", ".join(sorted(n for n in known if n))
        )

    def create_ticket(self, request: TicketCreateRequest) -> Ticket:
        """Create a new ticket."""
        data: dict[str, Any] = {
            "title": request.title,
            "group": request.group,
        }

        if request.customer:
            data["customer"] = request.customer
        if request.owner:
            data["owner"] = request.owner
        if request.ticket_type:
            data["type"] = request.ticket_type
        if request.state:
            data["state"] = self.validate_state(request.state)
        if request.priority:
            data["priority"] = self.validate_priority(request.priority)

        # Include initial article if provided
        if request.article_body:
            article: dict[str, Any] = {
                "body": request.article_body,
                "type": request.article_type.value,
                "internal": request.article_internal,
            }
            # Kein Rueckfall auf den Titel: die Oberflaeche laesst den Betreff
            # leer, ein abgeleiteter Betreff wiederholt nur den Titel.
            if request.article_subject:
                article["subject"] = request.article_subject
            if request.article_sender:
                article["sender"] = request.article_sender.value
            if request.article_origin_by_id is not None:
                article["origin_by_id"] = request.article_origin_by_id
            if request.article_content_type:
                article["content_type"] = request.article_content_type
            data["article"] = article

        result = self._request("POST", "/tickets", json=data)
        return Ticket.model_validate(result)

    def update_ticket(
        self,
        ticket_id: int,
        request: TicketUpdateRequest,
    ) -> Ticket:
        """Update an existing ticket."""
        data: dict[str, Any] = {}

        if request.title:
            data["title"] = request.title
        if request.group:
            data["group"] = request.group
        if request.owner:
            data["owner"] = request.owner
        if request.state:
            data["state"] = self.validate_state(request.state)
        if request.priority:
            data["priority"] = self.validate_priority(request.priority)
        if request.pending_time:
            data["pending_time"] = request.pending_time.isoformat()
        if request.article_body:
            data["article"] = {
                "body": request.article_body,
                "type": request.article_type.value,
                "internal": request.article_internal,
            }

        result = self._request("PUT", f"/tickets/{ticket_id}", json=data)
        return Ticket.model_validate(result)

    def delete_ticket(self, ticket_id: int) -> bool:
        """Delete a ticket."""
        self._request("DELETE", f"/tickets/{ticket_id}")
        return True

    def list_tickets(
        self,
        page: int = 1,
        per_page: int = 100,
        expand: bool = True,
    ) -> list[dict[str, Any]]:
        """List tickets with pagination (most recent first per Zammad default)."""
        params: dict[str, str | int] = {"page": page, "per_page": per_page}
        if expand:
            params["expand"] = "true"

        result = self._request("GET", "/tickets", params=params)
        return result if isinstance(result, list) else [result]

    def get_ticket_summary(self, ticket_id: int) -> dict[str, Any] | None:
        """Get the AI-generated summary of a ticket.

        Returns ``None`` while the summary is still being generated in the
        background; callers should retry after roughly 30 seconds.
        """
        result = self._request("POST", f"/tickets/{ticket_id}/summarize")
        return result or None  # type: ignore[return-value]

    def get_ticket_articles(self, ticket_id: int) -> list[Article]:
        """Get all articles for a ticket."""
        result = self._request("GET", f"/ticket_articles/by_ticket/{ticket_id}")
        articles_data = result.get("ticket_articles", []) if isinstance(result, dict) else result
        return [Article.model_validate(a) for a in articles_data]

    def create_article(self, request: ArticleCreateRequest) -> Article:
        """Create a new article on a ticket.

        If ``request.time_unit`` is set, a linked time accounting entry is
        booked on the ticket after the article has been created.
        """
        data: dict[str, Any] = {
            "ticket_id": request.ticket_id,
            "body": request.body,
            "type": request.type.value,
            "internal": request.internal,
        }

        if request.subject:
            data["subject"] = request.subject
        if request.to:
            data["to"] = request.to
        if request.cc:
            data["cc"] = request.cc
        if request.content_type:
            data["content_type"] = request.content_type
        if request.origin_by_id is not None:
            data["origin_by_id"] = request.origin_by_id
        if request.attachments:
            data["attachments"] = request.attachments

        result = self._request("POST", "/ticket_articles", json=data)
        article = Article.model_validate(result)

        if request.time_unit is not None:
            self.create_time_accounting(
                ticket_id=request.ticket_id,
                time_unit=request.time_unit,
                type_id=request.time_accounting_type_id,
                ticket_article_id=article.id,
            )

        return article

    def get_article(self, article_id: int) -> Article:
        """Get a single article by ID."""
        result = self._request("GET", f"/ticket_articles/{article_id}")
        return Article.model_validate(result)

    def get_article_attachment(
        self,
        ticket_id: int,
        article_id: int,
        attachment_id: int,
    ) -> tuple[bytes, str]:
        """Download an article attachment.

        Returns:
            Tuple of (raw content, content type).
        """
        response = self._raw_request(
            "GET", f"/ticket_attachment/{ticket_id}/{article_id}/{attachment_id}"
        )
        content_type = response.headers.get("Content-Type", "application/octet-stream")
        return response.content, content_type

    def create_time_accounting(
        self,
        ticket_id: int,
        time_unit: float,
        type_id: int | None = None,
        ticket_article_id: int | None = None,
    ) -> dict[str, Any]:
        """Book a time accounting entry on a ticket.

        Args:
            ticket_id: Ticket to book the time on.
            time_unit: Amount of time in the unit configured in Zammad
                (for example minutes). On instances configured for minutes,
                pass 60 for one hour.
            type_id: Optional time accounting type id.
            ticket_article_id: Optional article to link the entry to.

        Returns:
            The created time accounting entry as returned by Zammad.
        """
        data: dict[str, Any] = {"time_unit": str(time_unit)}
        if type_id is not None:
            data["type_id"] = type_id
        if ticket_article_id is not None:
            data["ticket_article_id"] = ticket_article_id

        result = self._request(
            "POST", f"/tickets/{ticket_id}/time_accountings", json=data
        )
        return result  # type: ignore[return-value]

    def get_time_accountings(self, ticket_id: int) -> list[dict[str, Any]]:
        """Get all time accounting entries for a ticket."""
        result = self._request("GET", f"/tickets/{ticket_id}/time_accountings")
        if isinstance(result, list):
            return result
        return cast("list[dict[str, Any]]", result.get("time_accountings", []))

    def get_time_accounting(self, ticket_id: int, entry_id: int) -> dict[str, Any]:
        """Get a single time accounting entry of a ticket."""
        result = self._request(
            "GET", f"/tickets/{ticket_id}/time_accountings/{entry_id}"
        )
        return result  # type: ignore[return-value]

    def update_time_accounting(
        self,
        ticket_id: int,
        entry_id: int,
        time_unit: float | None = None,
        type_id: int | None = None,
    ) -> dict[str, Any]:
        """Update a time accounting entry (requires admin.time_accounting)."""
        data: dict[str, Any] = {}
        if time_unit is not None:
            data["time_unit"] = str(time_unit)
        if type_id is not None:
            data["type_id"] = type_id

        result = self._request(
            "PUT", f"/tickets/{ticket_id}/time_accountings/{entry_id}", json=data
        )
        return result  # type: ignore[return-value]

    def delete_time_accounting(self, ticket_id: int, entry_id: int) -> bool:
        """Delete a time accounting entry (requires admin.time_accounting)."""
        self._request("DELETE", f"/tickets/{ticket_id}/time_accountings/{entry_id}")
        return True

    # Tag operations

    def get_ticket_tags(self, ticket_id: int) -> list[str]:
        """Get all tags attached to a ticket."""
        result = self._request(
            "GET", "/tags", params={"object": "Ticket", "o_id": ticket_id}
        )
        if isinstance(result, dict):
            return cast("list[str]", result.get("tags", []))
        return cast("list[str]", result)

    def add_ticket_tag(self, ticket_id: int, tag: str) -> bool:
        """Attach a tag to a ticket (creates the tag if it does not exist)."""
        self._request(
            "POST",
            "/tags/add",
            json={"item": tag, "object": "Ticket", "o_id": ticket_id},
        )
        return True

    def remove_ticket_tag(self, ticket_id: int, tag: str) -> bool:
        """Detach a tag from a ticket."""
        self._request(
            "DELETE",
            "/tags/remove",
            json={"item": tag, "object": "Ticket", "o_id": ticket_id},
        )
        return True

    def search_tags(self, term: str) -> list[dict[str, Any]]:
        """Search existing tags by term (autocomplete)."""
        result = self._request("GET", "/tag_search", params={"term": term})
        return result if isinstance(result, list) else [result]

    def list_tags(self) -> list[dict[str, Any]]:
        """List all tags with usage counts (admin.tag)."""
        result = self._request("GET", "/tag_list")
        return result if isinstance(result, list) else [result]

    def create_tag(self, name: str) -> dict[str, Any]:
        """Create a tag in the admin tag list (admin.tag)."""
        result = self._request("POST", "/tag_list", json={"name": name})
        return result  # type: ignore[return-value]

    def rename_tag(self, tag_id: int, name: str) -> dict[str, Any]:
        """Rename a tag in the admin tag list (admin.tag)."""
        result = self._request("PUT", f"/tag_list/{tag_id}", json={"name": name})
        return result  # type: ignore[return-value]

    def delete_tag(self, tag_id: int) -> bool:
        """Delete a tag from the admin tag list (admin.tag)."""
        self._request("DELETE", f"/tag_list/{tag_id}")
        return True

    # Link operations

    def get_ticket_links(self, ticket_id: int) -> dict[str, Any]:
        """Get all links of a ticket."""
        result = self._request(
            "GET",
            "/links",
            params={"link_object": "Ticket", "link_object_value": ticket_id},
        )
        return result  # type: ignore[return-value]

    def add_ticket_link(
        self,
        ticket_id: int,
        source_ticket_number: str,
        link_type: str = "normal",
    ) -> bool:
        """Link two tickets.

        Args:
            ticket_id: ID of the target ticket.
            source_ticket_number: Ticket *number* (not ID) of the source ticket.
            link_type: One of ``normal``, ``parent`` or ``child``.
        """
        self._request(
            "POST",
            "/links/add",
            json={
                "link_type": link_type,
                "link_object_target": "Ticket",
                "link_object_target_value": ticket_id,
                "link_object_source": "Ticket",
                "link_object_source_number": source_ticket_number,
            },
        )
        return True

    def remove_ticket_link(
        self,
        ticket_id: int,
        source_ticket_id: int,
        link_type: str = "normal",
    ) -> bool:
        """Remove a link between two tickets."""
        self._request(
            "DELETE",
            "/links/remove",
            json={
                "link_type": link_type,
                "link_object_target": "Ticket",
                "link_object_target_value": ticket_id,
                "link_object_source": "Ticket",
                "link_object_source_value": source_ticket_id,
            },
        )
        return True

    # Mention operations

    def list_mentions(self, ticket_id: int | None = None) -> list[dict[str, Any]]:
        """List mentions (ticket subscriptions) of the current user.

        Optionally filtered to a single ticket.
        """
        result = self._request("GET", "/mentions")
        mentions = result.get("mentions", result) if isinstance(result, dict) else result
        if not isinstance(mentions, list):
            mentions = [mentions]
        if ticket_id is not None:
            mentions = [
                m
                for m in mentions
                if m.get("mentionable_type") == "Ticket"
                and m.get("mentionable_id") == ticket_id
            ]
        return mentions

    def create_mention(self, ticket_id: int) -> dict[str, Any]:
        """Subscribe the current user to a ticket."""
        result = self._request(
            "POST",
            "/mentions",
            json={"mentionable_type": "Ticket", "mentionable_id": ticket_id},
        )
        return result  # type: ignore[return-value]

    def delete_mention(self, mention_id: int) -> bool:
        """Remove a mention (unsubscribe from a ticket)."""
        self._request("DELETE", f"/mentions/{mention_id}")
        return True

    # Shared draft operations

    def get_shared_draft(self, ticket_id: int) -> dict[str, Any]:
        """Get the shared draft of a ticket."""
        result = self._request("GET", f"/tickets/{ticket_id}/shared_draft")
        return result  # type: ignore[return-value]

    def create_shared_draft(
        self,
        ticket_id: int,
        new_article: dict[str, Any],
        ticket_attributes: dict[str, Any] | None = None,
        form_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a shared draft on a ticket."""
        data: dict[str, Any] = {
            "form_id": form_id or uuid.uuid4().hex,
            "new_article": new_article,
            "ticket_attributes": ticket_attributes or {},
        }
        result = self._request("PUT", f"/tickets/{ticket_id}/shared_draft", json=data)
        return result  # type: ignore[return-value]

    def update_shared_draft(
        self,
        ticket_id: int,
        new_article: dict[str, Any] | None = None,
        ticket_attributes: dict[str, Any] | None = None,
        form_id: str | None = None,
    ) -> dict[str, Any]:
        """Update the shared draft of a ticket."""
        data: dict[str, Any] = {}
        if form_id:
            data["form_id"] = form_id
        if new_article is not None:
            data["new_article"] = new_article
        if ticket_attributes is not None:
            data["ticket_attributes"] = ticket_attributes

        result = self._request("PATCH", f"/tickets/{ticket_id}/shared_draft", json=data)
        return result  # type: ignore[return-value]

    def delete_shared_draft(self, ticket_id: int) -> bool:
        """Delete the shared draft of a ticket."""
        self._request("DELETE", f"/tickets/{ticket_id}/shared_draft")
        return True

    # Checklist operations

    def get_checklist(self, checklist_id: int) -> dict[str, Any]:
        """Get a checklist by ID."""
        result = self._request("GET", f"/checklists/{checklist_id}")
        return result  # type: ignore[return-value]

    def create_checklist(
        self,
        ticket_id: int,
        template_id: int | None = None,
    ) -> dict[str, Any]:
        """Create a checklist on a ticket, optionally from a template."""
        data: dict[str, Any] = {"ticket_id": ticket_id}
        if template_id is not None:
            data["template_id"] = template_id

        result = self._request("POST", "/checklists", json=data)
        return result  # type: ignore[return-value]

    def update_checklist(
        self,
        checklist_id: int,
        name: str | None = None,
        sorted_item_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """Update name or item order of a checklist."""
        data: dict[str, Any] = {}
        if name is not None:
            data["name"] = name
        if sorted_item_ids is not None:
            data["sorted_item_ids"] = sorted_item_ids

        result = self._request("PATCH", f"/checklists/{checklist_id}", json=data)
        return result  # type: ignore[return-value]

    def delete_checklist(self, checklist_id: int) -> bool:
        """Delete a checklist."""
        self._request("DELETE", f"/checklists/{checklist_id}")
        return True

    def get_checklist_item(self, item_id: int) -> dict[str, Any]:
        """Get a checklist item by ID."""
        result = self._request("GET", f"/checklist_items/{item_id}")
        return result  # type: ignore[return-value]

    def create_checklist_item(
        self,
        checklist_id: int,
        text: str,
        checked: bool = False,
    ) -> dict[str, Any]:
        """Create a checklist item."""
        result = self._request(
            "POST",
            "/checklist_items",
            json={"checklist_id": checklist_id, "text": text, "checked": checked},
        )
        return result  # type: ignore[return-value]

    def update_checklist_item(
        self,
        item_id: int,
        text: str | None = None,
        checked: bool | None = None,
    ) -> dict[str, Any]:
        """Update a checklist item."""
        data: dict[str, Any] = {}
        if text is not None:
            data["text"] = text
        if checked is not None:
            data["checked"] = checked

        result = self._request("PATCH", f"/checklist_items/{item_id}", json=data)
        return result  # type: ignore[return-value]

    def delete_checklist_item(self, item_id: int) -> bool:
        """Delete a checklist item."""
        self._request("DELETE", f"/checklist_items/{item_id}")
        return True

    def list_checklist_templates(self) -> list[dict[str, Any]]:
        """List all checklist templates."""
        result = self._request("GET", "/checklist_templates")
        return result if isinstance(result, list) else [result]

    def get_checklist_template(self, template_id: int) -> dict[str, Any]:
        """Get a checklist template by ID."""
        result = self._request("GET", f"/checklist_templates/{template_id}")
        return result  # type: ignore[return-value]

    def create_checklist_template(
        self,
        name: str,
        items: list[str],
        active: bool = True,
    ) -> dict[str, Any]:
        """Create a checklist template."""
        result = self._request(
            "POST",
            "/checklist_templates",
            json={"name": name, "items": items, "active": active},
        )
        return result  # type: ignore[return-value]

    def update_checklist_template(
        self,
        template_id: int,
        name: str | None = None,
        items: list[str] | None = None,
        active: bool | None = None,
    ) -> dict[str, Any]:
        """Update a checklist template."""
        data: dict[str, Any] = {}
        if name is not None:
            data["name"] = name
        if items is not None:
            data["items"] = items
        if active is not None:
            data["active"] = active

        result = self._request(
            "PATCH", f"/checklist_templates/{template_id}", json=data
        )
        return result  # type: ignore[return-value]

    def delete_checklist_template(self, template_id: int) -> bool:
        """Delete a checklist template."""
        self._request("DELETE", f"/checklist_templates/{template_id}")
        return True

    def get_ticket_stats(
        self,
        group: str | None = None,
        max_scan_pages: int = 10,
    ) -> TicketStats:
        """Get ticket statistics with pagination support."""
        import time

        start_time = time.time()

        total = 0
        open_count = 0
        closed_count = 0
        pending_count = 0
        new_count = 0
        by_group: dict[str, int] = {}
        by_priority: dict[str, int] = {}

        page = 1
        while page <= max_scan_pages:
            params: dict[str, str | int] = {
                "query": "*",
                "page": page,
                "per_page": 100,
                "expand": "true",
            }

            result = self._request("GET", "/tickets/search", params=params)
            tickets_data = result.get("tickets", []) if isinstance(result, dict) else result

            if not tickets_data:
                break

            for ticket_data in tickets_data:
                total += 1

                # Count by state
                state = ticket_data.get("state", "")
                if isinstance(state, dict):
                    state = state.get("name", "")

                state_lower = str(state).lower()
                if "open" in state_lower:
                    open_count += 1
                elif "closed" in state_lower or "close" in state_lower:
                    closed_count += 1
                elif "pending" in state_lower:
                    pending_count += 1
                elif "new" in state_lower:
                    new_count += 1

                # Count by group
                group_data = ticket_data.get("group", "")
                if isinstance(group_data, dict):
                    group_name = group_data.get("name", "Unknown")
                else:
                    group_name = str(group_data) if group_data else "Unknown"

                if group is None or group_name == group:
                    by_group[group_name] = by_group.get(group_name, 0) + 1

                # Count by priority
                priority = ticket_data.get("priority", "")
                if isinstance(priority, dict):
                    priority_name = priority.get("name", "Unknown")
                else:
                    priority_name = str(priority) if priority else "Unknown"

                by_priority[priority_name] = by_priority.get(priority_name, 0) + 1

            # Check if we've reached the end
            if len(tickets_data) < 100:
                break

            page += 1

        elapsed_time = time.time() - start_time

        logger.info(
            "ticket_stats_calculated",
            total=total,
            open=open_count,
            closed=closed_count,
            pages_fetched=page,
            elapsed_seconds=elapsed_time,
        )

        return TicketStats(
            total=total,
            open=open_count,
            closed=closed_count,
            pending=pending_count,
            new=new_count,
            by_group=by_group if by_group else None,
            by_priority=by_priority if by_priority else None,
        )

    # User operations

    def get_user(self, user_id: int) -> User:
        """Get a user by ID."""
        result = self._request("GET", f"/users/{user_id}", params={"expand": "true"})
        return User.model_validate(result)

    def search_users(
        self,
        query: str | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> SearchResult:
        """Search for users."""
        params: dict[str, str | int] = {
            "page": page,
            "per_page": per_page,
            "expand": "true",
        }
        if query:
            params["query"] = query

        result = self._request("GET", "/users/search", params=params)

        if isinstance(result, dict):
            users_data = result.get("users", [])
            total_count = result.get("users_count", len(users_data))
        else:
            users_data = result
            total_count = len(users_data)

        users = [User.model_validate(u) for u in users_data]

        return SearchResult(
            items=users,
            total_count=total_count,
            page=page,
            per_page=per_page,
            total_pages=(total_count + per_page - 1) // per_page,
        )

    def create_user(self, request: UserCreateRequest) -> User:
        """Create a new user."""
        data: dict[str, Any] = {
            "active": request.active,
        }

        if request.login:
            data["login"] = request.login
        if request.firstname:
            data["firstname"] = request.firstname
        if request.lastname:
            data["lastname"] = request.lastname
        if request.email:
            data["email"] = request.email
        if request.phone:
            data["phone"] = request.phone
        if request.mobile:
            data["mobile"] = request.mobile
        if request.organization:
            data["organization"] = request.organization
        if request.password:
            data["password"] = request.password

        result = self._request("POST", "/users", json=data)
        return User.model_validate(result)

    def update_user(self, user_id: int, **kwargs: Any) -> User:
        """Update a user."""
        result = self._request("PUT", f"/users/{user_id}", json=kwargs)
        return User.model_validate(result)

    def delete_user(self, user_id: int) -> bool:
        """Delete a user."""
        self._request("DELETE", f"/users/{user_id}")
        return True

    def get_current_user(self) -> User:
        """Get the currently authenticated user."""
        result = self._request("GET", "/users/me")
        return User.model_validate(result)

    def list_users(self, page: int = 1, per_page: int = 100) -> list[User]:
        """List users with pagination."""
        params: dict[str, str | int] = {
            "page": page,
            "per_page": per_page,
            "expand": "true",
        }
        result = self._request("GET", "/users", params=params)
        users_data = result if isinstance(result, list) else [result]
        return [User.model_validate(u) for u in users_data]

    def create_data_privacy_task(
        self,
        deletable_id: int,
        deletable_type: str = "User",
    ) -> dict[str, Any]:
        """Start a data privacy deletion task (admin.data_privacy).

        This is Zammad's recommended way to delete users: it also removes
        their tickets and related data. Cannot be undone.
        """
        result = self._request(
            "POST",
            "/data_privacy_tasks",
            json={"deletable_type": deletable_type, "deletable_id": deletable_id},
        )
        return result  # type: ignore[return-value]

    # Organization operations

    def get_organization(self, org_id: int) -> Organization:
        """Get an organization by ID."""
        result = self._request("GET", f"/organizations/{org_id}", params={"expand": "true"})
        return Organization.model_validate(result)

    def search_organizations(
        self,
        query: str | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> SearchResult:
        """Search for organizations."""
        params: dict[str, str | int] = {
            "page": page,
            "per_page": per_page,
            "expand": "true",
        }
        if query:
            params["query"] = query

        result = self._request("GET", "/organizations/search", params=params)

        if isinstance(result, dict):
            orgs_data = result.get("organizations", [])
            total_count = result.get("organizations_count", len(orgs_data))
        else:
            orgs_data = result
            total_count = len(orgs_data)

        orgs = [Organization.model_validate(o) for o in orgs_data]

        return SearchResult(
            items=orgs,
            total_count=total_count,
            page=page,
            per_page=per_page,
            total_pages=(total_count + per_page - 1) // per_page,
        )

    def create_organization(self, request: OrganizationCreateRequest) -> Organization:
        """Create a new organization."""
        data: dict[str, Any] = {
            "name": request.name,
            "shared": request.shared,
            "active": request.active,
        }

        if request.note:
            data["note"] = request.note
        if request.domain:
            data["domain"] = request.domain

        result = self._request("POST", "/organizations", json=data)
        return Organization.model_validate(result)

    def update_organization(self, org_id: int, **kwargs: Any) -> Organization:
        """Update an organization."""
        result = self._request("PUT", f"/organizations/{org_id}", json=kwargs)
        return Organization.model_validate(result)

    def delete_organization(self, org_id: int) -> bool:
        """Delete an organization."""
        self._request("DELETE", f"/organizations/{org_id}")
        return True

    def list_organizations(
        self, page: int = 1, per_page: int = 100
    ) -> list[Organization]:
        """List organizations with pagination."""
        params: dict[str, str | int] = {
            "page": page,
            "per_page": per_page,
            "expand": "true",
        }
        result = self._request("GET", "/organizations", params=params)
        orgs_data = result if isinstance(result, list) else [result]
        return [Organization.model_validate(o) for o in orgs_data]

    # Group operations

    def get_group(self, group_id: int) -> Group:
        """Get a group by ID."""
        # Check cache first
        if group_id in self._groups_cache:
            return self._groups_cache[group_id]

        result = self._request("GET", f"/groups/{group_id}", params={"expand": "true"})
        group = Group.model_validate(result)

        self._groups_cache[group_id] = group
        return group

    def list_groups(self) -> list[Group]:
        """List all groups."""
        result = self._request("GET", "/groups", params={"expand": "true"})
        groups_data = result.get("groups", []) if isinstance(result, dict) else result
        groups = [Group.model_validate(g) for g in groups_data]

        # Update cache
        for group in groups:
            self._groups_cache[group.id] = group

        return groups

    def create_group(self, request: GroupCreateRequest) -> Group:
        """Create a new group."""
        data: dict[str, Any] = {
            "name": request.name,
            "active": request.active,
        }
        if request.note:
            data["note"] = request.note

        result = self._request("POST", "/groups", json=data)
        group = Group.model_validate(result)
        self._groups_cache[group.id] = group
        return group

    def update_group(self, group_id: int, **kwargs: Any) -> Group:
        """Update a group."""
        result = self._request("PUT", f"/groups/{group_id}", json=kwargs)
        group = Group.model_validate(result)
        self._groups_cache[group.id] = group
        return group

    def delete_group(self, group_id: int) -> bool:
        """Delete a group (only possible without references)."""
        self._request("DELETE", f"/groups/{group_id}")
        self._groups_cache.pop(group_id, None)
        return True

    # Role operations

    def list_roles(self) -> list[dict[str, Any]]:
        """List all roles (admin.role)."""
        result = self._request("GET", "/roles", params={"expand": "true"})
        return result if isinstance(result, list) else [result]

    def get_role(self, role_id: int) -> dict[str, Any]:
        """Get a role by ID (admin.role)."""
        result = self._request("GET", f"/roles/{role_id}")
        return result  # type: ignore[return-value]

    def create_role(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create a role (admin.role)."""
        result = self._request("POST", "/roles", json=data)
        return result  # type: ignore[return-value]

    def update_role(self, role_id: int, data: dict[str, Any]) -> dict[str, Any]:
        """Update a role (admin.role)."""
        result = self._request("PUT", f"/roles/{role_id}", json=data)
        return result  # type: ignore[return-value]

    # Online notification operations

    def list_online_notifications(self) -> list[dict[str, Any]]:
        """List online notifications of the current user."""
        result = self._request(
            "GET", "/online_notifications", params={"expand": "true"}
        )
        return result if isinstance(result, list) else [result]

    def get_online_notification(self, notification_id: int) -> dict[str, Any]:
        """Get a single online notification."""
        result = self._request("GET", f"/online_notifications/{notification_id}")
        return result  # type: ignore[return-value]

    def mark_online_notification_seen(self, notification_id: int) -> dict[str, Any]:
        """Mark an online notification as seen."""
        result = self._request(
            "PUT", f"/online_notifications/{notification_id}", json={"seen": True}
        )
        return result  # type: ignore[return-value]

    def mark_all_online_notifications_read(self) -> bool:
        """Mark all online notifications as read."""
        self._request("POST", "/online_notifications/mark_all_as_read")
        return True

    def delete_online_notification(self, notification_id: int) -> bool:
        """Delete an online notification."""
        self._request("DELETE", f"/online_notifications/{notification_id}")
        return True

    # Object manager attribute operations

    def list_object_attributes(self) -> list[dict[str, Any]]:
        """List all object manager attributes (admin.object)."""
        result = self._request("GET", "/object_manager_attributes")
        return result if isinstance(result, list) else [result]

    def get_object_attribute(self, attribute_id: int) -> dict[str, Any]:
        """Get an object manager attribute by ID (admin.object)."""
        result = self._request("GET", f"/object_manager_attributes/{attribute_id}")
        return result  # type: ignore[return-value]

    def create_object_attribute(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create an object manager attribute (admin.object)."""
        result = self._request("POST", "/object_manager_attributes", json=data)
        return result  # type: ignore[return-value]

    def update_object_attribute(
        self, attribute_id: int, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Update an object manager attribute (admin.object)."""
        result = self._request(
            "PUT", f"/object_manager_attributes/{attribute_id}", json=data
        )
        return result  # type: ignore[return-value]

    def execute_object_migrations(self) -> dict[str, Any]:
        """Apply pending object manager attribute changes (admin.object)."""
        result = self._request("POST", "/object_manager_attributes_execute_migrations")
        return result  # type: ignore[return-value]

    # Ticket state and priority administration

    def get_ticket_state(self, state_id: int) -> dict[str, Any]:
        """Get a ticket state by ID."""
        result = self._request("GET", f"/ticket_states/{state_id}")
        return result  # type: ignore[return-value]

    def create_ticket_state(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create a ticket state (admin.object)."""
        result = self._request("POST", "/ticket_states", json=data)
        self._states_cache.clear()
        return result  # type: ignore[return-value]

    def update_ticket_state(self, state_id: int, data: dict[str, Any]) -> dict[str, Any]:
        """Update a ticket state (admin.object)."""
        result = self._request("PUT", f"/ticket_states/{state_id}", json=data)
        self._states_cache.clear()
        return result  # type: ignore[return-value]

    def delete_ticket_state(self, state_id: int) -> bool:
        """Delete a ticket state (admin.object, only without references)."""
        self._request("DELETE", f"/ticket_states/{state_id}")
        self._states_cache.clear()
        return True

    def get_priority(self, priority_id: int) -> dict[str, Any]:
        """Get a ticket priority by ID."""
        result = self._request("GET", f"/ticket_priorities/{priority_id}")
        return result  # type: ignore[return-value]

    def create_priority(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create a ticket priority (admin.object)."""
        result = self._request("POST", "/ticket_priorities", json=data)
        self._priorities_cache.clear()
        return result  # type: ignore[return-value]

    def update_priority(self, priority_id: int, data: dict[str, Any]) -> dict[str, Any]:
        """Update a ticket priority (admin.object)."""
        result = self._request("PUT", f"/ticket_priorities/{priority_id}", json=data)
        self._priorities_cache.clear()
        return result  # type: ignore[return-value]

    def delete_priority(self, priority_id: int) -> bool:
        """Delete a ticket priority (admin.object, only without references)."""
        self._request("DELETE", f"/ticket_priorities/{priority_id}")
        self._priorities_cache.clear()
        return True

    # SLA operations

    def list_slas(self) -> list[dict[str, Any]]:
        """List all SLAs (admin.sla)."""
        result = self._request("GET", "/slas", params={"expand": "true"})
        return result if isinstance(result, list) else [result]

    def get_sla(self, sla_id: int) -> dict[str, Any]:
        """Get an SLA by ID (admin.sla)."""
        result = self._request("GET", f"/slas/{sla_id}")
        return result  # type: ignore[return-value]

    def create_sla(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create an SLA (admin.sla)."""
        result = self._request("POST", "/slas", json=data)
        return result  # type: ignore[return-value]

    def update_sla(self, sla_id: int, data: dict[str, Any]) -> dict[str, Any]:
        """Update an SLA (admin.sla)."""
        result = self._request("PUT", f"/slas/{sla_id}", json=data)
        return result  # type: ignore[return-value]

    def delete_sla(self, sla_id: int) -> bool:
        """Delete an SLA (admin.sla)."""
        self._request("DELETE", f"/slas/{sla_id}")
        return True

    # Calendar operations

    def list_calendars(self) -> list[dict[str, Any]]:
        """List all calendars (admin.calendar)."""
        result = self._request("GET", "/calendars", params={"expand": "true"})
        return result if isinstance(result, list) else [result]

    def get_calendar(self, calendar_id: int) -> dict[str, Any]:
        """Get a calendar by ID (admin.calendar)."""
        result = self._request("GET", f"/calendars/{calendar_id}")
        return result  # type: ignore[return-value]

    def create_calendar(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create a calendar (admin.calendar)."""
        result = self._request("POST", "/calendars", json=data)
        return result  # type: ignore[return-value]

    def update_calendar(self, calendar_id: int, data: dict[str, Any]) -> dict[str, Any]:
        """Update a calendar (admin.calendar)."""
        result = self._request("PUT", f"/calendars/{calendar_id}", json=data)
        return result  # type: ignore[return-value]

    def delete_calendar(self, calendar_id: int) -> bool:
        """Delete a calendar (admin.calendar)."""
        self._request("DELETE", f"/calendars/{calendar_id}")
        return True

    # User access token operations

    def list_access_tokens(self) -> dict[str, Any]:
        """List access tokens of the current user (user_preferences.access_token)."""
        result = self._request("GET", "/user_access_token")
        return result  # type: ignore[return-value]

    def create_access_token(
        self,
        name: str,
        permissions: list[str],
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        """Create an access token for the current user.

        The token value is only returned once by Zammad.
        """
        data: dict[str, Any] = {"name": name, "permission": permissions}
        if expires_at:
            data["expires_at"] = expires_at

        result = self._request("POST", "/user_access_token", json=data)
        return result  # type: ignore[return-value]

    def delete_access_token(self, token_id: int) -> bool:
        """Delete an access token of the current user."""
        self._request("DELETE", f"/user_access_token/{token_id}")
        return True

    # Knowledge base operations

    def kb_init(self) -> dict[str, Any]:
        """Load all knowledge base data (bases, locales, categories, answers)."""
        result = self._request("POST", "/knowledge_bases/init")
        return result  # type: ignore[return-value]

    def get_kb_answer(
        self,
        kb_id: int,
        answer_id: int,
        include_contents: int | None = None,
    ) -> dict[str, Any]:
        """Get a knowledge base answer.

        Args:
            kb_id: Knowledge base ID.
            answer_id: Answer ID.
            include_contents: Translation ID whose body content should be
                included in the response.
        """
        params: dict[str, str | int] = {}
        if include_contents is not None:
            params["include_contents"] = include_contents

        result = self._request(
            "GET", f"/knowledge_bases/{kb_id}/answers/{answer_id}", params=params
        )
        return result  # type: ignore[return-value]

    def create_kb_answer(self, kb_id: int, data: dict[str, Any]) -> dict[str, Any]:
        """Create a knowledge base answer (knowledge_base.editor)."""
        result = self._request("POST", f"/knowledge_bases/{kb_id}/answers", json=data)
        return result  # type: ignore[return-value]

    def update_kb_answer(
        self, kb_id: int, answer_id: int, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Update a knowledge base answer (knowledge_base.editor)."""
        result = self._request(
            "PATCH", f"/knowledge_bases/{kb_id}/answers/{answer_id}", json=data
        )
        return result  # type: ignore[return-value]

    def delete_kb_answer(self, kb_id: int, answer_id: int) -> bool:
        """Delete a knowledge base answer (knowledge_base.editor)."""
        self._request("DELETE", f"/knowledge_bases/{kb_id}/answers/{answer_id}")
        return True

    def set_kb_answer_state(
        self, kb_id: int, answer_id: int, state: str
    ) -> dict[str, Any]:
        """Change the publication state of a knowledge base answer.

        Args:
            kb_id: Knowledge base ID.
            answer_id: Answer ID.
            state: One of ``internal``, ``publish``, ``archive``, ``unarchive``.
        """
        valid_states = {"internal", "publish", "archive", "unarchive"}
        if state not in valid_states:
            raise ValueError(f"state must be one of {sorted(valid_states)}")

        result = self._request(
            "POST", f"/knowledge_bases/{kb_id}/answers/{answer_id}/{state}"
        )
        return result  # type: ignore[return-value]

    def get_kb_category(self, kb_id: int, category_id: int) -> dict[str, Any]:
        """Get a knowledge base category."""
        result = self._request(
            "GET", f"/knowledge_bases/{kb_id}/categories/{category_id}"
        )
        return result  # type: ignore[return-value]

    def create_kb_category(self, kb_id: int, data: dict[str, Any]) -> dict[str, Any]:
        """Create a knowledge base category (knowledge_base.editor)."""
        result = self._request(
            "POST", f"/knowledge_bases/{kb_id}/categories", json=data
        )
        return result  # type: ignore[return-value]

    def update_kb_category(
        self, kb_id: int, category_id: int, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Update a knowledge base category (knowledge_base.editor)."""
        result = self._request(
            "PATCH", f"/knowledge_bases/{kb_id}/categories/{category_id}", json=data
        )
        return result  # type: ignore[return-value]

    def delete_kb_category(self, kb_id: int, category_id: int) -> bool:
        """Delete a knowledge base category (knowledge_base.editor)."""
        self._request("DELETE", f"/knowledge_bases/{kb_id}/categories/{category_id}")
        return True

    def get_ticket_states(self) -> list[dict[str, Any]]:
        """Get all available ticket states."""
        if "states" in self._states_cache:
            return self._states_cache["states"]

        result = self._request("GET", "/ticket_states", params={"expand": "true"})
        states = result.get("ticket_states", []) if isinstance(result, dict) else result
        self._states_cache["states"] = states
        return states

    def get_priorities(self) -> list[dict[str, Any]]:
        """Get all available priorities."""
        if "priorities" in self._priorities_cache:
            return self._priorities_cache["priorities"]

        result = self._request("GET", "/ticket_priorities", params={"expand": "true"})
        priorities = result.get("ticket_priorities", []) if isinstance(result, dict) else result
        self._priorities_cache["priorities"] = priorities
        return priorities

    def clear_caches(self) -> None:
        """Clear all caches."""
        self._groups_cache.clear()
        self._states_cache.clear()
        self._priorities_cache.clear()
        logger.info("caches_cleared")

    def close(self) -> None:
        """Close the HTTP client."""
        if self._client:
            self._client.close()
            self._client = None

    def __enter__(self) -> ZammadClient:
        """Context manager entry."""
        return self

    def __exit__(self, *args: Any) -> None:
        """Context manager exit."""
        self.close()
