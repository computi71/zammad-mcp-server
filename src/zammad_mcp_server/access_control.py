"""Access control and permission management for Zammad MCP Server."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any

import structlog

logger = structlog.get_logger()


class Permission(Enum):
    """Permission levels for MCP tools."""

    DENIED = auto()
    READ_ONLY = auto()
    WRITE = auto()
    ADMIN = auto()


class ToolCategory(Enum):
    """Categories of MCP tools for access control."""

    TICKETS = "tickets"
    USERS = "users"
    ORGANIZATIONS = "organizations"
    GROUPS = "groups"
    ADMIN = "admin"
    SYSTEM = "system"
    KNOWLEDGE_BASE = "knowledge_base"
    ALL = "all"


# Mapping of tools to their categories
TOOL_CATEGORIES: dict[str, ToolCategory] = {
    # Ticket tools
    "get_ticket": ToolCategory.TICKETS,
    "list_tickets": ToolCategory.TICKETS,
    "search_tickets": ToolCategory.TICKETS,
    "create_ticket": ToolCategory.TICKETS,
    "update_ticket": ToolCategory.TICKETS,
    "delete_ticket": ToolCategory.TICKETS,
    "get_ticket_summary": ToolCategory.TICKETS,
    "get_ticket_articles": ToolCategory.TICKETS,
    "get_article": ToolCategory.TICKETS,
    "get_article_attachment": ToolCategory.TICKETS,
    "create_article": ToolCategory.TICKETS,
    "create_time_accounting": ToolCategory.TICKETS,
    "get_time_accountings": ToolCategory.TICKETS,
    "get_time_accounting": ToolCategory.TICKETS,
    "update_time_accounting": ToolCategory.TICKETS,
    "delete_time_accounting": ToolCategory.TICKETS,
    "get_ticket_stats": ToolCategory.TICKETS,
    "get_ticket_tags": ToolCategory.TICKETS,
    "add_ticket_tag": ToolCategory.TICKETS,
    "remove_ticket_tag": ToolCategory.TICKETS,
    "search_tags": ToolCategory.TICKETS,
    "get_ticket_links": ToolCategory.TICKETS,
    "add_ticket_link": ToolCategory.TICKETS,
    "remove_ticket_link": ToolCategory.TICKETS,
    "list_mentions": ToolCategory.TICKETS,
    "create_mention": ToolCategory.TICKETS,
    "delete_mention": ToolCategory.TICKETS,
    "get_shared_draft": ToolCategory.TICKETS,
    "create_shared_draft": ToolCategory.TICKETS,
    "update_shared_draft": ToolCategory.TICKETS,
    "delete_shared_draft": ToolCategory.TICKETS,
    "get_checklist": ToolCategory.TICKETS,
    "create_checklist": ToolCategory.TICKETS,
    "update_checklist": ToolCategory.TICKETS,
    "delete_checklist": ToolCategory.TICKETS,
    "get_checklist_item": ToolCategory.TICKETS,
    "create_checklist_item": ToolCategory.TICKETS,
    "update_checklist_item": ToolCategory.TICKETS,
    "delete_checklist_item": ToolCategory.TICKETS,
    # User tools
    "get_user": ToolCategory.USERS,
    "list_users": ToolCategory.USERS,
    "search_users": ToolCategory.USERS,
    "create_user": ToolCategory.USERS,
    "update_user": ToolCategory.USERS,
    "delete_user": ToolCategory.USERS,
    "create_data_privacy_task": ToolCategory.USERS,
    "get_current_user": ToolCategory.USERS,
    # Organization tools
    "get_organization": ToolCategory.ORGANIZATIONS,
    "list_organizations": ToolCategory.ORGANIZATIONS,
    "search_organizations": ToolCategory.ORGANIZATIONS,
    "create_organization": ToolCategory.ORGANIZATIONS,
    "update_organization": ToolCategory.ORGANIZATIONS,
    "delete_organization": ToolCategory.ORGANIZATIONS,
    # Group tools
    "get_group": ToolCategory.GROUPS,
    "list_groups": ToolCategory.GROUPS,
    "create_group": ToolCategory.GROUPS,
    "update_group": ToolCategory.GROUPS,
    "delete_group": ToolCategory.GROUPS,
    # Admin tools
    "get_ticket_states": ToolCategory.ADMIN,
    "get_ticket_state": ToolCategory.ADMIN,
    "create_ticket_state": ToolCategory.ADMIN,
    "update_ticket_state": ToolCategory.ADMIN,
    "delete_ticket_state": ToolCategory.ADMIN,
    "get_priorities": ToolCategory.ADMIN,
    "get_priority": ToolCategory.ADMIN,
    "create_priority": ToolCategory.ADMIN,
    "update_priority": ToolCategory.ADMIN,
    "delete_priority": ToolCategory.ADMIN,
    "list_tags": ToolCategory.ADMIN,
    "create_tag": ToolCategory.ADMIN,
    "rename_tag": ToolCategory.ADMIN,
    "delete_tag": ToolCategory.ADMIN,
    "list_roles": ToolCategory.ADMIN,
    "get_role": ToolCategory.ADMIN,
    "create_role": ToolCategory.ADMIN,
    "update_role": ToolCategory.ADMIN,
    "list_object_attributes": ToolCategory.ADMIN,
    "get_object_attribute": ToolCategory.ADMIN,
    "create_object_attribute": ToolCategory.ADMIN,
    "update_object_attribute": ToolCategory.ADMIN,
    "execute_object_migrations": ToolCategory.ADMIN,
    "list_slas": ToolCategory.ADMIN,
    "get_sla": ToolCategory.ADMIN,
    "create_sla": ToolCategory.ADMIN,
    "update_sla": ToolCategory.ADMIN,
    "delete_sla": ToolCategory.ADMIN,
    "list_calendars": ToolCategory.ADMIN,
    "get_calendar": ToolCategory.ADMIN,
    "create_calendar": ToolCategory.ADMIN,
    "update_calendar": ToolCategory.ADMIN,
    "delete_calendar": ToolCategory.ADMIN,
    "list_checklist_templates": ToolCategory.ADMIN,
    "get_checklist_template": ToolCategory.ADMIN,
    "create_checklist_template": ToolCategory.ADMIN,
    "update_checklist_template": ToolCategory.ADMIN,
    "delete_checklist_template": ToolCategory.ADMIN,
    "list_access_tokens": ToolCategory.ADMIN,
    "create_access_token": ToolCategory.ADMIN,
    "delete_access_token": ToolCategory.ADMIN,
    # System tools
    "health_check": ToolCategory.SYSTEM,
    "get_server_info": ToolCategory.SYSTEM,
    "get_allowed_tools": ToolCategory.SYSTEM,
    "list_online_notifications": ToolCategory.SYSTEM,
    "get_online_notification": ToolCategory.SYSTEM,
    "mark_online_notification_seen": ToolCategory.SYSTEM,
    "mark_all_online_notifications_read": ToolCategory.SYSTEM,
    "delete_online_notification": ToolCategory.SYSTEM,
    # Knowledge base tools
    "list_knowledge_bases": ToolCategory.KNOWLEDGE_BASE,
    "get_kb_answer": ToolCategory.KNOWLEDGE_BASE,
    "create_kb_answer": ToolCategory.KNOWLEDGE_BASE,
    "update_kb_answer": ToolCategory.KNOWLEDGE_BASE,
    "delete_kb_answer": ToolCategory.KNOWLEDGE_BASE,
    "set_kb_answer_state": ToolCategory.KNOWLEDGE_BASE,
    "get_kb_category": ToolCategory.KNOWLEDGE_BASE,
    "create_kb_category": ToolCategory.KNOWLEDGE_BASE,
    "update_kb_category": ToolCategory.KNOWLEDGE_BASE,
    "delete_kb_category": ToolCategory.KNOWLEDGE_BASE,
}


@dataclass
class AccessPolicy:
    """Access policy configuration."""

    # Default permission for all tools
    default_permission: Permission = Permission.READ_ONLY

    # Category permissions
    category_permissions: dict[ToolCategory, Permission] = field(default_factory=dict)

    # Specific tool permissions (overrides category)
    tool_permissions: dict[str, Permission] = field(default_factory=dict)

    # Denied tools (takes precedence)
    denied_tools: set[str] = field(default_factory=set)

    # Allowed ticket scopes (for read filtering)
    allowed_groups: set[str] | None = None
    allowed_organizations: set[int] | None = None

    # Rate limiting
    rate_limit_per_minute: int = 60

    def __post_init__(self) -> None:
        """Validate and normalize the policy."""
        # Ensure ALL category covers everything if set
        if ToolCategory.ALL in self.category_permissions:
            all_perm = self.category_permissions[ToolCategory.ALL]
            for cat in ToolCategory:
                if cat != ToolCategory.ALL and cat not in self.category_permissions:
                    self.category_permissions[cat] = all_perm


class AccessController:
    """Controller for managing access permissions to MCP tools."""

    def __init__(self, policy: AccessPolicy | None = None) -> None:
        """Initialize with an access policy."""
        self.policy = policy or AccessPolicy()
        self._access_log: list[dict[str, Any]] = []

    def can_execute(self, tool_name: str) -> bool:
        """Check if a tool can be executed."""
        # Check explicitly denied tools first
        if self._is_denied(tool_name):
            return False

        # Get permission level
        permission = self._get_permission(tool_name)
        return permission != Permission.DENIED

    def can_read(self, tool_name: str) -> bool:
        """Check if read operations are allowed."""
        permission = self._get_permission(tool_name)
        return permission in (Permission.READ_ONLY, Permission.WRITE, Permission.ADMIN)

    def can_write(self, tool_name: str) -> bool:
        """Check if write operations are allowed."""
        permission = self._get_permission(tool_name)
        return permission in (Permission.WRITE, Permission.ADMIN)

    def can_admin(self, tool_name: str) -> bool:
        """Check if admin operations are allowed."""
        permission = self._get_permission(tool_name)
        return permission == Permission.ADMIN

    def _is_denied(self, tool_name: str) -> bool:
        """Check if tool is explicitly denied (exact or pattern match)."""
        if tool_name in self.policy.denied_tools:
            return True

        return any(
            fnmatch.fnmatch(tool_name, pattern) for pattern in self.policy.denied_tools
        )

    def _get_permission(self, tool_name: str) -> Permission:
        """Get the permission level for a tool."""
        # Check explicit tool permission first
        if tool_name in self.policy.tool_permissions:
            return self.policy.tool_permissions[tool_name]

        # Check category permission
        category = TOOL_CATEGORIES.get(tool_name, ToolCategory.ALL)
        if category in self.policy.category_permissions:
            return self.policy.category_permissions[category]

        # Fall back to default
        return self.policy.default_permission

    def filter_ticket(self, ticket: dict[str, Any]) -> dict[str, Any] | None:
        """Filter ticket data based on policy restrictions."""
        # Check group restrictions
        if self.policy.allowed_groups is not None:
            group = ticket.get("group", "")
            if isinstance(group, dict):
                group = group.get("name", "")
            if group not in self.policy.allowed_groups:
                return None

        # Check organization restrictions
        if self.policy.allowed_organizations is not None:
            org_id = ticket.get("organization_id")
            if org_id is not None and org_id not in self.policy.allowed_organizations:
                return None

        return ticket

    def log_access(
        self,
        tool_name: str,
        allowed: bool,
        client_info: dict[str, Any] | None = None,
    ) -> None:
        """Log an access attempt."""
        import time

        entry = {
            "timestamp": time.time(),
            "tool": tool_name,
            "allowed": allowed,
            "permission": self._get_permission(tool_name).name,
            "client": client_info or {},
        }
        self._access_log.append(entry)

        if not allowed:
            logger.warning(
                "access_denied",
                tool=tool_name,
                client=client_info,
            )

    def get_access_log(self, limit: int = 100) -> list[dict[str, Any]]:
        """Get recent access log entries."""
        return self._access_log[-limit:]

    @classmethod
    def from_env(cls) -> AccessController:
        """Create an access controller from environment variables."""
        import os

        # Parse allowed categories
        allowed_categories_str = os.getenv("MCP_ALLOWED_CATEGORIES", "all")
        allowed_categories = {cat.strip().lower() for cat in allowed_categories_str.split(",")}

        # Categories that additionally get ADMIN permission (deletes etc.)
        admin_categories_str = os.getenv("MCP_ADMIN_CATEGORIES", "")
        admin_categories = {
            cat.strip().lower() for cat in admin_categories_str.split(",") if cat.strip()
        }

        # Build category permissions
        category_permissions: dict[ToolCategory, Permission] = {}

        if "all" in allowed_categories:
            category_permissions[ToolCategory.ALL] = Permission.WRITE
        else:
            for cat in ToolCategory:
                if cat.value in allowed_categories:
                    category_permissions[cat] = Permission.WRITE
                else:
                    category_permissions[cat] = Permission.DENIED

        # ADMIN can only be granted for categories that are also allowed;
        # MCP_ADMIN_CATEGORIES must not enable otherwise blocked categories.
        for cat in ToolCategory:
            if cat.value in admin_categories and (
                "all" in allowed_categories or cat.value in allowed_categories
            ):
                category_permissions[cat] = Permission.ADMIN

        # Parse denied tools
        denied_tools_str = os.getenv("MCP_DENIED_TOOLS", "")
        denied_tools = {tool.strip() for tool in denied_tools_str.split(",") if tool.strip()}

        # Parse allowed groups
        allowed_groups_str = os.getenv("MCP_ALLOWED_GROUPS", "")
        allowed_groups = None
        if allowed_groups_str:
            allowed_groups = {g.strip() for g in allowed_groups_str.split(",")}

        policy = AccessPolicy(
            default_permission=Permission.READ_ONLY,
            category_permissions=category_permissions,
            denied_tools=denied_tools,
            allowed_groups=allowed_groups,
        )

        return cls(policy)

    def get_allowed_tools(self) -> list[str]:
        """Get list of all allowed tools based on current policy."""
        allowed = []
        for tool_name in TOOL_CATEGORIES:
            if self.can_execute(tool_name):
                allowed.append(tool_name)
        return sorted(allowed)

    def get_tool_info(self) -> list[dict[str, str]]:
        """Get detailed information about all tools and their permissions."""
        info = []
        for tool_name, category in sorted(TOOL_CATEGORIES.items()):
            permission = self._get_permission(tool_name)
            is_denied = self._is_denied(tool_name)
            info.append({
                "tool": tool_name,
                "category": category.value,
                "permission": permission.name,
                "accessible": str(not is_denied and permission != Permission.DENIED),
            })
        return info
