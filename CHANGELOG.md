# Changelog

## Unreleased

### Added
- `create_ticket` now accepts an optional `ticket_type` parameter. It is mapped
  to the Zammad API `type` field (e.g. `Problem`, `Incident`, `Request`); the
  distinct parameter name avoids shadowing the Python builtin `type` and mirrors
  the existing `article_type` mapping. When omitted, the system default applies.
- `create_ticket` accepts `owner`, `article_sender`, `article_origin_by_id` and
  `article_content_type`. Without them the opening article always ended up as
  `sender: Agent` with no `origin_by`, which is wrong for anything that was
  reported: the opening article belongs to the reporter, not to the agent
  processing the ticket. All four are documented attributes of
  `POST /api/v1/tickets` and its embedded `article` object.
- `ArticleSender` enum (`Agent`, `Customer`, `System`) — the three values the
  Zammad API accepts. An unknown sender raises instead of being ignored,
  because the sender decides whom the article belongs to.
- `ZammadClient.validate_state` and `validate_priority` check a name against
  `/api/v1/ticket_states` and `/api/v1/ticket_priorities` and raise a
  `ValueError` listing the valid names.

### Fixed
- **States defined by the installation were silently discarded.** `state` and
  `priority` were coerced into fixed enums with
  `contextlib.suppress(ValueError)`, so any value the enum did not know was
  dropped without a trace: `update_ticket(state="Spam")` returned HTTP 200 and
  changed nothing. On a grown installation this affects roughly half the
  states. Both are now plain strings, validated against the live installation.
- `create_ticket` no longer derives the article subject from the ticket title.
  The web UI leaves the subject empty; the fallback made every ticket created
  through the API carry its title twice.

## 0.3.0 (Fork: computi71)

### Added
- Full coverage of the documented Zammad REST API: 117 MCP tools (previously 29).
  New tools were verified against https://docs.zammad.org/en/latest/api/.
  - Tickets: `list_tickets`, `get_ticket_summary` (AI summary), `get_article`,
    `get_article_attachment` (Base64 download)
  - Time accounting: `get_time_accounting`, `update_time_accounting`,
    `delete_time_accounting`
  - Tags: `get_ticket_tags`, `add_ticket_tag`, `remove_ticket_tag`,
    `search_tags`, `list_tags`, `create_tag`, `rename_tag`, `delete_tag`
  - Links: `get_ticket_links`, `add_ticket_link`, `remove_ticket_link`
  - Mentions: `list_mentions`, `create_mention`, `delete_mention`
  - Shared drafts: `get_shared_draft`, `create_shared_draft`,
    `update_shared_draft`, `delete_shared_draft`
  - Checklists: full CRUD for checklists, items and templates (13 tools)
  - Users: `list_users`, `create_data_privacy_task` (recommended deletion)
  - Organizations: `list_organizations`
  - Groups: `update_group`, `delete_group`
  - Roles: `list_roles`, `get_role`, `create_role`, `update_role`
  - States/priorities administration: get/create/update/delete for both
  - Online notifications: list, get, mark seen, mark all read, delete
  - Object manager attributes: list, get, create, update, execute migrations
  - SLAs and calendars: full CRUD
  - User access tokens: `list_access_tokens`, `create_access_token`,
    `delete_access_token`
  - Knowledge base (new category `knowledge_base`): `list_knowledge_bases`,
    answers incl. publish/archive workflow, categories
- `create_article` now supports `content_type`, `origin_by_id` and
  `attachments` (Base64) as documented.
- `update_ticket` now supports `pending_time` and adding an article in the
  same call, matching the documented API behaviour.
- New environment variable `MCP_ADMIN_CATEGORIES` grants ADMIN-level access
  (deletions, destructive admin operations) per category. Without it, allowed
  categories remain limited to WRITE, so admin-level tools stay blocked.

### Fixed
- Pydantic models (`Ticket`, `User`, `Organization`, `Group`, `StateBrief`) now
  accept snake_case field names from the REST API via `populate_by_name=True`,
  completing the 0.2.0 fix that only covered `Article`.
- Empty HTTP responses (e.g. from DELETE endpoints) no longer raise JSON
  decoding errors.
- `get_ticket` returns a structured error object instead of raising when group
  based filtering denies access.
- Repaired the pre-existing test suite (respx route ordering, echoing create
  mocks, environment leakage) and removed stale access-control entries for
  never-implemented tools (`merge_tickets`, `link_tickets`, `search`,
  `full_text_search`, `get_tags`).

### Notes
- The Generic CTI API is intentionally not exposed: it uses its own inbound
  authentication and does not fit the MCP model.
- Lint (ruff) and strict type checking (mypy) are clean; 150 tests pass.

## 0.2.0 (Fork: computi71)

### Neu
- Werkzeug `create_time_accounting`: bucht Zeit auf einem Ticket ueber die
  Zammad-Zeiterfassung (`POST /tickets/{id}/time_accountings`). Die Zeit wird in
  der im Zammad konfigurierten Einheit angegeben (z. B. Minuten; 60 = 1 Stunde).
- Werkzeug `get_time_accountings`: liest die erfassten Zeiten eines Tickets aus
  und liefert zusaetzlich die Gesamtsumme.
- `create_article` akzeptiert optional `time_unit` (und
  `time_accounting_type_id`). Ist `time_unit` gesetzt, wird nach dem Anlegen der
  Notiz automatisch eine mit dem Artikel verknuepfte Zeitbuchung erstellt.

### Behoben
- `Article`-Modell akzeptiert jetzt auch die von der Zammad-API gelieferten
  Feldnamen (`populate_by_name=True`). Damit funktionieren `create_article` und
  `get_ticket_articles` wieder, die zuvor an `ticketId`/`ticket_id` scheiterten.

### Hinweise
- Die neuen Werkzeuge liegen in der Zugriffskategorie `tickets`. Die bestehende
  Konfiguration (`MCP_ALLOWED_CATEGORIES=tickets,groups,system`) deckt sie ab,
  es ist keine Aenderung noetig.
- Fuer das Buchen von Zeit genuegt die Token-Berechtigung `ticket.agent`.
