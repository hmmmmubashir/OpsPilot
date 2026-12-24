"""Protocol, STDIO subprocess, authentication, and authorization tests for OpsPilot MCP."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.memory import create_client_server_memory_streams
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.security import generate_mcp_token, hash_mcp_token, hash_password
from app.mcp.auth import MCPAuthError, MCPScopeError, authenticate_mcp_request
from app.mcp.servers.stdio_server import create_opspilot_mcp_server
from app.models.mcp_token import ALLOWED_MCP_READ_SCOPES, MCPToken
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.project import Project
from app.models.user import User


def _test_settings() -> Settings:
    return Settings(
        auth_jwt_secret_key="x" * 40,
        auth_csrf_secret_key="y" * 40,
        auth_rate_limit_enabled=False,
    )


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _seed_mcp_actor(
    db: Session,
    *,
    role: str = MembershipRole.MEMBER.value,
    scopes: list[str] | None = None,
    expires_delta: timedelta = timedelta(days=7),
    revoked: bool = False,
    user_active: bool = True,
) -> tuple[Organization, Project, User, MCPToken, str]:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        email=f"mcp-user-{suffix}@example.com",
        password_hash=hash_password("StrongPass123!"),
        full_name="MCP Test User",
        is_active=user_active,
    )
    db.add(user)
    db.flush()

    org = Organization(name=f"MCP Org {suffix}", slug=f"mcp-org-{suffix}")
    db.add(org)
    db.flush()

    membership = Membership(organization_id=org.id, user_id=user.id, role=role)
    db.add(membership)

    proj = Project(organization_id=org.id, name="MCP Target Project", slug=f"proj-{suffix}")
    db.add(proj)
    db.flush()

    raw_token, prefix = generate_mcp_token()
    now = datetime.now(UTC)
    created_at = now - timedelta(hours=1)
    token_row = MCPToken(
        user_id=user.id,
        organization_id=org.id,
        project_id=proj.id,
        name="Test MCP Token",
        token_prefix=prefix,
        token_hash=hash_mcp_token(raw_token),
        scopes_json=scopes if scopes is not None else list(ALLOWED_MCP_READ_SCOPES),
        created_at=created_at,
        expires_at=now + expires_delta,
        revoked_at=(now if revoked else None),
    )
    db.add(token_row)
    db.commit()
    return org, proj, user, token_row, raw_token


@asynccontextmanager
async def _connected_mcp_client(
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
    token: str,
):
    server = create_opspilot_mcp_server(
        session_factory=session_factory,
        settings=settings,
        token_supplier=lambda: token,
    )
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams

        async with anyio.create_task_group() as tg:
            tg.start_soon(
                server._lowlevel_server.run,
                server_read,
                server_write,
                server._lowlevel_server.create_initialization_options(),
            )
            async with ClientSession(client_read, client_write) as session:
                init_result = await session.initialize()
                try:
                    yield session, init_result
                finally:
                    tg.cancel_scope.cancel()


def test_mcp_auth_rejects_invalid_expired_revoked_inactive_membership_and_cross_project(
    db_engine: Engine,
) -> None:
    """Verify strict MCP token authentication & re-checked membership/scope enforcement."""
    factory = _session_factory(db_engine)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        with factory() as db:
            org_a, proj_a, user_a, token_a, raw_a = _seed_mcp_actor(db)
            org_b, proj_b, user_b, _token_b, _raw_b = _seed_mcp_actor(db)
            other_proj = Project(
                organization_id=org_a.id,
                name="Other Project",
                slug=f"other-{uuid.uuid4().hex[:6]}",
            )
            db.add(other_proj)
            db.commit()
            org_ids.extend([org_a.id, org_b.id])
            user_ids.extend([user_a.id, user_b.id])

            # 1. Valid credential succeeds and sets last_used_at
            ctx = authenticate_mcp_request(db, raw_a, required_scope="knowledge:read")
            assert ctx.project.id == proj_a.id
            assert ctx.organization.id == org_a.id
            assert ctx.user.id == user_a.id
            assert ctx.token.last_used_at is not None

            # 2. Cross-project and cross-organization attempts denied
            with pytest.raises(MCPScopeError):
                authenticate_mcp_request(
                    db,
                    raw_a,
                    required_scope="knowledge:read",
                    requested_project_id=other_proj.id,
                )
            with pytest.raises(MCPScopeError):
                authenticate_mcp_request(
                    db,
                    raw_a,
                    required_scope="knowledge:read",
                    requested_project_id=proj_b.id,
                )

            # 3. Invalid/malformed tokens fail opaquely
            for bad in ("", "invalid-token", f"{raw_a[:-4]}xxxx"):
                with pytest.raises(MCPAuthError):
                    authenticate_mcp_request(db, bad)

            # 4. Revoked token rejected
            token_a.revoked_at = datetime.now(UTC)
            db.commit()
            with pytest.raises(MCPAuthError):
                authenticate_mcp_request(db, raw_a)
            token_a.revoked_at = None

            # 5. Expired token rejected
            token_a.expires_at = datetime.now(UTC) - timedelta(seconds=5)
            db.commit()
            with pytest.raises(MCPAuthError):
                authenticate_mcp_request(db, raw_a)
            token_a.expires_at = datetime.now(UTC) + timedelta(days=2)

            # 6. Inactive user rejected
            user_a.is_active = False
            db.commit()
            with pytest.raises(MCPAuthError):
                authenticate_mcp_request(db, raw_a)
            user_a.is_active = True

            # 7. Narrow scope token cannot call other scopes
            token_a.scopes_json = ["knowledge:read"]
            db.commit()
            with pytest.raises(MCPScopeError):
                authenticate_mcp_request(db, raw_a, required_scope="investigations:read")

            # 8. Deleted/revoked org membership immediately invalidates unexpired token
            mem = db.scalar(
                select(Membership).where(
                    Membership.organization_id == org_a.id,
                    Membership.user_id == user_a.id,
                )
            )
            assert mem is not None
            db.delete(mem)
            db.commit()
            with pytest.raises(MCPAuthError):
                authenticate_mcp_request(db, raw_a)
    finally:
        with factory() as cleanup:
            for oid in org_ids:
                org = cleanup.get(Organization, oid)
                if org is not None:
                    cleanup.delete(org)
            for uid in user_ids:
                usr = cleanup.get(User, uid)
                if usr is not None:
                    cleanup.delete(usr)
            cleanup.commit()


def test_mcp_protocol_handshake_discovery_annotations_and_error_bounds(
    db_engine: Engine,
) -> None:
    """Verify official MCP SDK handshake, readOnly tool discovery, resources, and validation."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        with factory() as db:
            org, proj, user, _tok, raw_token = _seed_mcp_actor(db)
            org_ids.append(org.id)
            user_ids.append(user.id)

        async def _exercise() -> None:
            async with _connected_mcp_client(
                session_factory=factory,
                settings=settings,
                token=raw_token,
            ) as (session, init_result):
                assert init_result.server_info.name == "OpsPilot"

                tools_resp = await session.list_tools()
                tool_names = {t.name for t in tools_resp.tools}
                assert tool_names == {
                    "search_project_knowledge",
                    "search_code_entities",
                    "get_code_entity",
                    "get_entity_relationships",
                    "list_repository_snapshots",
                    "list_investigations",
                    "get_investigation_report",
                }
                for tool in tools_resp.tools:
                    assert tool.annotations is not None
                    assert tool.annotations.read_only_hint is True
                    assert tool.annotations.destructive_hint is False

                resources_resp = await session.list_resources()
                uris = {str(r.uri) for r in resources_resp.resources}
                assert "opspilot://project/overview" in uris
                assert "opspilot://project/snapshots" in uris

                templates_resp = await session.list_resource_templates()
                tmpl_uris = {str(t.uri_template) for t in templates_resp.resource_templates}
                assert "opspilot://project/investigations/{investigation_id}/report" in tmpl_uris

                prompts_resp = await session.list_prompts()
                prompt_names = {p.name for p in prompts_resp.prompts}
                assert prompt_names == {
                    "prepare_repository_investigation",
                    "explain_code_evidence",
                    "analyze_entity_dependencies",
                }

                # Limit exceeding cap returns structured MCP tool error without crashing
                bad_limit = await session.call_tool(
                    "search_project_knowledge",
                    {"query": "auth handler", "limit": 50},
                )
                assert bad_limit.is_error is True

                bad_depth = await session.call_tool(
                    "get_entity_relationships",
                    {"entity_id": str(uuid.uuid4()), "depth": 5},
                )
                assert bad_depth.is_error is True

                # Supplying wrong project_id returns clean MCP authorization error
                wrong_proj = await session.call_tool(
                    "list_investigations",
                    {"project_id": str(uuid.uuid4())},
                )
                assert wrong_proj.is_error is True

                # Project overview resource returns scoped metadata without secrets
                overview = await session.read_resource("opspilot://project/overview")
                text_content = overview.contents[0].text
                assert str(proj.id) in text_content
                assert raw_token not in text_content

                # Prompt renders grounded investigation instructions cleanly
                prompt_res = await session.get_prompt(
                    "prepare_repository_investigation",
                    {"question": "Why does token validation fail?"},
                )
                assert prompt_res.messages

        anyio.run(_exercise)
    finally:
        with factory() as cleanup:
            for oid in org_ids:
                o = cleanup.get(Organization, oid)
                if o is not None:
                    cleanup.delete(o)
            for uid in user_ids:
                u = cleanup.get(User, uid)
                if u is not None:
                    cleanup.delete(u)
            cleanup.commit()


def test_mcp_stdio_subprocess_entrypoint_and_missing_token_exit() -> None:
    """Verify real `python -m app.mcp.server` STDIO handshake and missing-token failure."""
    backend_dir = str(Path(__file__).resolve().parents[1])
    clean_env = dict(os.environ)
    clean_env.pop("OPSPILOT_MCP_TOKEN", None)

    missing_proc = subprocess.run(
        [sys.executable, "-m", "app.mcp.server"],
        cwd=backend_dir,
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert missing_proc.returncode == 1
    assert missing_proc.stdout == ""
    assert "OPSPILOT_MCP_TOKEN" in missing_proc.stderr

    async def _run_stdio_client() -> None:
        env_with_token = dict(os.environ)
        env_with_token["OPSPILOT_MCP_TOKEN"] = "opmcp_dummy_stdio_handshake_token_123456"
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.mcp.server"],
            cwd=backend_dir,
            env=env_with_token,
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init = await session.initialize()
                assert init.server_info.name == "OpsPilot"
                tools = await session.list_tools()
                assert len(tools.tools) == 7

    anyio.run(_run_stdio_client)
