from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
from pathlib import Path
from uuid import UUID

import uvicorn
from temporalio.client import Client

from tin_lite import x_web
from tin_lite.catalog import sync_builtin_workflows
from tin_lite.code_storage import CodeStorage
from tin_lite.community import PrivateCopyError, private_key, validate_all
from tin_lite.db import Database, apply_migrations
from tin_lite.rollouts import parse_rollout_filename, render_rollout_trace
from tin_lite.schedules import TemporalScheduleService
from tin_lite.settings import get_settings
from tin_lite.system_wiki import sync_system_wiki

ROOT = Path(__file__).parents[2]
logger = logging.getLogger(__name__)


async def _migrate() -> None:
    settings = get_settings()
    applied = await apply_migrations(settings.migration_dsn, ROOT / "migrations")
    print("applied migrations:", ", ".join(applied) if applied else "none")


async def _replay_check() -> int:
    from tin_lite.replay_check import (
        UNCHECKED,
        quiet_temporal_logs,
        render,
        replay_open_workflows,
    )

    settings = get_settings()
    quiet_temporal_logs()
    try:
        temporal = await Client.connect(
            settings.temporal_endpoint,
            namespace=settings.temporal_namespace,
            api_key=settings.temporal_api_key.get_secret_value(),
            tls=True,
        )
        report = await replay_open_workflows(temporal, task_queue=settings.task_queue)
    except Exception as exc:  # noqa: BLE001 — reported; the deploy decides what follows
        print(f"the replay check could not run: {type(exc).__name__}: {str(exc)[:300]}")
        return UNCHECKED
    print(render(report))
    return report.exit_code


async def _repair_schedule_timeouts(*, apply: bool) -> None:
    settings = get_settings()
    temporal = await Client.connect(
        settings.temporal_endpoint,
        namespace=settings.temporal_namespace,
        api_key=settings.temporal_api_key.get_secret_value(),
        tls=True,
    )
    service = TemporalScheduleService(client=temporal, settings=settings)
    # Read Temporal itself: stored schedules can outlive their product configuration.
    async for schedule in await temporal.list_schedules():
        prefix = "tin-lite-project-workflow:"
        if not schedule.id.startswith(prefix):
            continue
        configured_id = str(UUID(schedule.id.removeprefix(prefix)))
        changed = await service.remove_legacy_review_timeout(configured_id, apply=apply)
        action = ("updated" if apply else "would update") if changed else "unchanged"
        print(f"{action}: {schedule.id}")


async def _create_project(name: str, repo_id: str) -> None:
    settings = get_settings()
    storage = CodeStorage(
        organization=settings.code_storage_org,
        private_key=settings.code_storage_api_key.get_secret_value(),
        repo_prefix=settings.code_storage_repo_prefix,
    )
    await storage.ensure_repo(repo_id)
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        project = await database.create_project(name=name, state_repo_id=repo_id)
    finally:
        await database.close()
    print(project.id)


async def _sync_builtins() -> None:
    settings = get_settings()
    storage = CodeStorage(
        organization=settings.code_storage_org,
        private_key=settings.code_storage_api_key.get_secret_value(),
        repo_prefix=settings.code_storage_repo_prefix,
    )
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        system_wiki = await sync_system_wiki(
            storage=storage,
            source_root=ROOT / "system_wiki",
        )
        await sync_builtin_workflows(
            database=database,
            storage=storage,
            system_wiki=system_wiki,
        )
    finally:
        await database.close()
    print("built-in workflow catalog synchronized")


async def _grant_project_access(project_id: UUID, clerk_user_id: str) -> None:
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        project = await database.get_project(project_id)
        if project is None:
            raise SystemExit(f"project {project_id} does not exist")
        await database.grant_project_membership(
            project_id=project_id,
            clerk_user_id=clerk_user_id,
        )
    finally:
        await database.close()
    print(f"granted access to project {project_id}")


async def _grant_workspace_access(workspace_id: UUID, clerk_user_id: str) -> None:
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        workspace = await database.get_workspace(workspace_id)
        if workspace is None:
            raise SystemExit(f"workspace {workspace_id} does not exist")
        await database.grant_workspace_membership(
            workspace_id=workspace_id,
            clerk_user_id=clerk_user_id,
        )
    finally:
        await database.close()
    print(f"granted administration of workspace {workspace_id}")


async def _set_billing_funding(
    workspace_id: UUID, funding: str, *, reason: str, operator: str
) -> None:
    """Operator-only: managed clients Tin bills by invoice start paid runs without credits."""
    from tin_lite.billing import BillingService
    from tin_lite.billing_contracts import BillingError

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        billing = BillingService(database=database, settings=settings)
        result = await billing.set_funding(workspace_id, funding, reason=reason, operator=operator)
    except LookupError:
        raise SystemExit(
            f"workspace {workspace_id} has no billing account; open its Billing page once first"
        ) from None
    except BillingError as error:
        raise SystemExit(str(error)) from None
    finally:
        await database.close()
    state = "now" if result["changed"] else "already"
    print(f"workspace {workspace_id} is {state} {funding}")


async def _record_invoice_payment(workspace_id: UUID, amount_usd: str, *, reference: str) -> None:
    """Operator-only: an invoice a managed client paid outside Stripe."""
    from tin_lite.billing import BillingService
    from tin_lite.billing_contracts import BillingError, usd_nanos

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        billing = BillingService(database=database, settings=settings)
        result = await billing.record_invoice_payment(
            workspace_id, usd_nanos(amount_usd), reference=reference
        )
    except LookupError:
        raise SystemExit(f"workspace {workspace_id} has no billing account") from None
    except (BillingError, ValueError) as error:
        raise SystemExit(str(error)) from None
    finally:
        await database.close()
    action = "recorded" if result["recorded"] else "already recorded"
    print(f"{action} ${amount_usd} for {reference}; still unpaid: ${result['used_usd']}")


async def grant_credits(
    billing, find_user_ids, *, email: str, amount_usd: str, reference: str, allow_large: bool
) -> dict:
    """Operator-only: promotional credits for the Tin user with this email, such as a
    hackathon's. Refuses before writing anything when the email names no single Tin user."""
    from tin_lite.billing_contracts import BillingError, usd, usd_nanos

    try:
        amount = usd_nanos(amount_usd)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    email = email.strip().lower()
    user_ids = await find_user_ids(email)
    if not user_ids:
        raise SystemExit(f"no Tin user has the email {email}")
    if len(user_ids) > 1:
        raise SystemExit(f"{len(user_ids)} Tin users have the email {email}; grant by hand")
    try:
        result = await billing.grant_promo_credit(
            user_ids[0], amount, reference=reference, allow_large=allow_large
        )
    except LookupError as error:
        raise SystemExit(f"{email}: {error}") from None
    except BillingError as error:
        raise SystemExit(str(error)) from None
    return {
        "email": email,
        "workspace_id": result["workspace_id"],
        "amount_usd": usd(amount),
        "reference": reference.strip(),
        "status": "granted" if result["granted"] else "already_granted",
        "balance_usd": result["balance_usd"],
    }


async def _grant_credits(email: str, amount_usd: str, *, reference: str, allow_large: bool) -> None:
    from tin_lite.auth import ClerkAuth
    from tin_lite.billing import BillingService

    settings = get_settings()
    auth = ClerkAuth(settings)
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        result = await grant_credits(
            BillingService(database=database, settings=settings),
            auth.user_ids_by_email,
            email=email,
            amount_usd=amount_usd,
            reference=reference,
            allow_large=allow_large,
        )
    finally:
        await database.close()
        await auth.close()
    print(json.dumps(result))


async def promo_command(claims, find_user_ids, primary_email, args) -> list[dict]:
    """Operator-only promotion commands (promo_claims.py). Returns the JSON lines to print."""
    from datetime import datetime

    from tin_lite.billing_contracts import BillingError, usd_nanos
    from tin_lite.promo_claims import emails_in

    async def one_user(email: str) -> str:
        user_ids = await find_user_ids(email.strip().lower())
        if len(user_ids) != 1:
            raise SystemExit(f"{len(user_ids)} Tin users have the email {email}")
        return user_ids[0]

    try:
        if args.command == "promo-campaign":
            when = {
                key: datetime.fromisoformat(value) if value else None
                for key, value in (("opens_at", args.opens), ("closes_at", args.closes))
            }
            for key, value in when.items():
                if value is not None and value.tzinfo is None:
                    raise SystemExit(
                        f"--{key.removesuffix('_at').replace('_', '-')} needs a UTC offset"
                    )
            return [
                await claims.save_campaign(
                    args.slug,
                    name=args.name,
                    amount_nanos=usd_nanos(args.amount_usd) if args.amount_usd else None,
                    max_claims=args.max_claims,
                    gate=args.gate,
                    sponsorship_confirmed=args.confirmed,
                    allow_large=args.allow_large,
                    **when,
                )
            ]
        if args.command == "promo-participants":
            text = args.file.read_text(encoding="utf-8")
            emails = emails_in(text)
            if not emails:
                raise SystemExit(f"no email addresses in {args.file}")
            return [{"emails_read": len(emails), **await claims.add_entrants(args.slug, emails)}]
        if args.command == "promo-claims":
            rows = await claims.claims(args.slug)
            for row in rows:
                row["email"] = await primary_email(row["clerk_user_id"])
            return rows
        if args.command == "promo-decide":
            user_id = await one_user(args.email)
            return [await claims.decide(args.slug, user_id, approve=args.decision == "approve")]
    except (ValueError, LookupError, BillingError) as error:
        raise SystemExit(str(error)) from None
    raise SystemExit(f"unknown command {args.command}")


async def _promo(args) -> None:
    from tin_lite.auth import ClerkAuth
    from tin_lite.billing import BillingService
    from tin_lite.promo_claims import PromoClaims

    settings = get_settings()
    auth = ClerkAuth(settings)
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        claims = PromoClaims(
            BillingService(database=database, settings=settings), auth.verified_emails
        )
        lines = await promo_command(claims, auth.user_ids_by_email, auth.primary_email, args)
    finally:
        await database.close()
        await auth.close()
    for line in lines:
        print(json.dumps(line))


async def _import_ai_visibility(project_id: UUID, path: Path) -> None:
    """Operator-only: store a week's AI Visibility report for a project, replacing that week's
    report if one is stored. The project's AI Visibility tab shows once it has one."""
    from tin_lite.ai_visibility import AIVisibilityStore, parse_report

    try:
        report = parse_report(await asyncio.to_thread(path.read_bytes))
    except (OSError, ValueError) as error:
        raise SystemExit(f"{path}: {error}") from None
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        if await database.pool.fetchval("SELECT 1 FROM projects WHERE id = $1", project_id) is None:
            raise SystemExit(f"project {project_id} does not exist")
        replaced = await AIVisibilityStore(database).save(project_id, report)
    finally:
        await database.close()
    answers = len(report.answers)
    action = "replaced" if replaced else "stored"
    print(f"{action} the week of {report.week_start} for project {project_id}: {answers} answers")


async def _rb2b_channel(project_id: UUID, channel: str, name: str) -> None:
    """Operator-only: the Slack channel a managed client's RB2B visitors are posted to, in
    Tin's own workspace, or `none` to stop posting them."""
    import re

    channel = channel.strip()
    clear = channel.lower() == "none"
    if not clear and not re.fullmatch(r"[A-Z0-9]{1,32}", channel):
        raise SystemExit(f"{channel} is not a Slack channel ID (like C0CH02TLTQ8), or none")
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        updated = await database.pool.fetchval(
            """UPDATE rb2b_hooks SET slack_channel_id = $2, slack_channel_name = $3
               WHERE project_id = $1 RETURNING project_id""",
            project_id,
            None if clear else channel,
            "" if clear else name.strip().removeprefix("#")[:100],
        )
    finally:
        await database.close()
    if updated is None:
        raise SystemExit(f"project {project_id} has no RB2B address; set it up on Integrations")
    if clear:
        print(f"RB2B visitors of project {project_id} are no longer posted to Slack")
        return
    print(f"RB2B visitors of project {project_id} post to {name or channel}")
    if settings.rb2b_slack_project_id is None:
        print("TIN_LITE_RB2B_SLACK_PROJECT_ID is unset here, so nothing posts until it is set")


async def _notifications_channel(
    project_id: UUID, channel: str, name: str, daily_post: str | None = None
) -> None:
    """Operator-only: a managed client's notifications channel in Tin's own Slack workspace
    (tin-<client>-notifications), where accepted connection requests are posted, and its RB2B
    visitors too; or `none` to clear it. `daily_post` turns the one post each morning on or
    off (notifications_daily.py); left out, it stays as it is."""
    import re

    channel = channel.strip()
    clear = channel.lower() == "none"
    if not clear and not re.fullmatch(r"[A-Z0-9]{1,32}", channel):
        raise SystemExit(f"{channel} is not a Slack channel ID (like C0CH02TLTQ8), or none")
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        if await database.pool.fetchval("SELECT 1 FROM projects WHERE id = $1", project_id) is None:
            raise SystemExit(f"project {project_id} does not exist")
        if clear:
            await database.pool.execute(
                "DELETE FROM notification_channels WHERE project_id = $1", project_id
            )
        else:
            await database.pool.execute(
                """INSERT INTO notification_channels (project_id, channel_id, channel_name)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (project_id) DO UPDATE SET channel_id = EXCLUDED.channel_id,
                       -- The same channel keeps its name when none is given.
                       channel_name = CASE WHEN EXCLUDED.channel_name = ''
                               AND notification_channels.channel_id = EXCLUDED.channel_id
                           THEN notification_channels.channel_name
                           ELSE EXCLUDED.channel_name END,
                       updated_at = now()""",
                project_id,
                channel,
                name.strip().removeprefix("#")[:100],
            )
            if daily_post is not None:
                await database.pool.execute(
                    """UPDATE notification_channels SET daily_post = $2, updated_at = now()
                       WHERE project_id = $1""",
                    project_id,
                    daily_post == "on",
                )
        daily = await database.pool.fetchrow(
            """SELECT n.daily_post, p.timezone FROM notification_channels n
               JOIN projects p ON p.id = n.project_id WHERE n.project_id = $1""",
            project_id,
        )
    finally:
        await database.close()
    if clear:
        print(f"project {project_id} has no notifications channel; its RB2B channel, if any, stays")
        return
    print(f"project {project_id} posts its notifications to {name or channel}")
    if daily is not None and daily["daily_post"]:
        print(
            f"one daily post at 9:00 {daily['timezone'] or 'UTC'} (the project's time zone) lists "
            "requests, replies, accepts, visitors, blog posts gone live and the LinkedIn "
            "campaigns; the post per accept, the evening visitor digest, the campaigns' own "
            "summary and the note about a merged blog post are off, and Tin's message after an "
            "accept waits until the weekday after the post"
        )
    elif daily_post == "off":
        print(
            "the daily post is off; each accept, the evening visitor digest and the campaigns' "
            "summary post again"
        )
    if settings.rb2b_slack_project_id is None:
        print("TIN_LITE_RB2B_SLACK_PROJECT_ID is unset here, so nothing posts until it is set")


async def _main_channel(
    project_id: UUID, channel: str, name: str, tag: str | None, posts: str | None
) -> None:
    """Operator-only: a managed client's main channel in Tin's own Slack workspace
    (tin-<client>), who is tagged there and which messages post in it (main_channel.py); or
    `none` to clear it. `tag` and `posts` left out stay as they are; `--tag none` and
    `--posts none` clear them."""
    import re

    from tin_lite import main_channel

    channel = channel.strip()
    clear = channel.lower() == "none"
    if not clear and not re.fullmatch(r"[A-Z0-9]{1,32}", channel):
        raise SystemExit(f"{channel} is not a Slack channel ID (like C0CH02TLTQ8), or none")
    if tag is not None:
        tag = tag.strip()
        if tag.lower() != "none" and not re.fullmatch(r"[UW][A-Z0-9]{1,31}", tag):
            raise SystemExit(f"{tag} is not a Slack user ID (like U0AAAAAAAAA), or none")
    kinds: list[str] | None = None
    if posts is not None:
        named = {kind.strip() for kind in posts.split(",")}
        kinds = [] if posts.strip().lower() == "none" else sorted(named)
        unknown = [kind for kind in kinds if kind not in main_channel.KINDS]
        if unknown:
            raise SystemExit(
                f"{', '.join(unknown)} is not a message; choose from "
                f"{', '.join(main_channel.KINDS)}, or none"
            )
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        if await database.pool.fetchval("SELECT 1 FROM projects WHERE id = $1", project_id) is None:
            raise SystemExit(f"project {project_id} does not exist")
        if clear:
            await database.pool.execute(
                "DELETE FROM main_channels WHERE project_id = $1", project_id
            )
        else:
            await database.pool.execute(
                """INSERT INTO main_channels (project_id, channel_id, channel_name)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (project_id) DO UPDATE SET channel_id = EXCLUDED.channel_id,
                       channel_name = EXCLUDED.channel_name, updated_at = now()""",
                project_id,
                channel,
                name.strip().removeprefix("#")[:100],
            )
            if tag is not None:
                await database.pool.execute(
                    """UPDATE main_channels SET tag_slack_user = $2, updated_at = now()
                       WHERE project_id = $1""",
                    project_id,
                    None if tag.lower() == "none" else tag,
                )
            if kinds is not None:
                # Nothing from before a message was turned on is posted.
                await database.pool.execute(
                    """UPDATE main_channels SET posts = $2::text[], updated_at = now(),
                           posts_since = CASE WHEN posts @> $2::text[] THEN posts_since
                                              ELSE now() END
                       WHERE project_id = $1""",
                    project_id,
                    kinds,
                )
        row = await database.pool.fetchrow(
            "SELECT tag_slack_user, posts FROM main_channels WHERE project_id = $1", project_id
        )
    finally:
        await database.close()
    if clear or row is None:
        print(f"project {project_id} has no main channel, so Tin posts nothing in one")
        return
    on = ", ".join(row["posts"]) or "none, so nothing posts there yet"
    print(f"project {project_id} has {name or channel} as its main channel")
    print(f"messages on: {on}")
    print(f"tagged: {row['tag_slack_user'] or 'no one'}")
    if settings.rb2b_slack_project_id is None:
        print("TIN_LITE_RB2B_SLACK_PROJECT_ID is unset here, so nothing posts until it is set")


async def _slack_user(member: str, slack_user: str) -> None:
    """Operator-only: a teammate's Slack user in Tin's own workspace, tagged on messages about
    people who came through their LinkedIn, in every project; or `none` to forget it."""
    import re

    member, slack_user = member.strip(), slack_user.strip()
    clear = slack_user.lower() == "none"
    if not clear and not re.fullmatch(r"[UW][A-Z0-9]{1,31}", slack_user):
        raise SystemExit(f"{slack_user} is not a Slack user ID (like U0AAAAAAAAA), or none")
    database = Database(get_settings().runtime_dsn)
    await database.connect()
    try:
        projects = await database.pool.fetch(
            """SELECT p.name FROM project_memberships m JOIN projects p ON p.id = m.project_id
               WHERE m.clerk_user_id = $1 ORDER BY 1""",
            member,
        )
        if not projects and not clear:
            raise SystemExit(f"{member} is not a member of any project")
        if clear:
            await database.pool.execute("DELETE FROM member_slack_users WHERE member = $1", member)
        else:
            await database.pool.execute(
                """INSERT INTO member_slack_users (member, slack_user) VALUES ($1, $2)
                   ON CONFLICT (member) DO UPDATE SET slack_user = EXCLUDED.slack_user,
                       updated_at = now()""",
                member,
                slack_user,
            )
    finally:
        await database.close()
    if clear:
        print(f"{member} has no Slack user; the main channel's own tag is used")
        return
    print(f"{member} is tagged as {slack_user}; they are in {len(projects)} project(s)")


async def _hidden_files(args) -> None:
    """Operator-only: the files whose older versions a project's members can't read, though the
    Tin team can (hidden_files.py)."""
    from tin_lite.hidden_files import normalize_pattern, parse_before

    before = None
    try:
        if args.action != "list":
            pattern = normalize_pattern(args.pattern)
        if args.action == "add" and args.before is not None:
            before = parse_before(args.before)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        if await database.get_project(args.project_id) is None:
            raise SystemExit(f"project {args.project_id} not found")
        if args.action == "add":
            await database.hide_files(args.project_id, pattern, before)
        elif args.action == "remove" and not await database.unhide_files(args.project_id, pattern):
            raise SystemExit(f"project {args.project_id} hides nothing at {pattern}")
        rows = await database.list_hidden_files(args.project_id)
    finally:
        await database.close()
    if not rows:
        print(f"project {args.project_id} hides no files from its members")
        return
    print(f"project {args.project_id} hides these files from its members:")
    for row in rows:
        when = f"versions last changed before {row.before.isoformat()}" if row.before else "always"
        print(f"  {row.path_pattern}  {when}")
    if settings.work_team_project_id is None:
        print("TIN_LITE_WORK_TEAM_PROJECT_ID is unset here, so no one counts as the Tin team")


async def _circleback(args) -> None:
    """Operator-only: a project's Circleback webhook address, its signing secret, or how its
    meetings are filing (circleback.py)."""
    import sys

    from tin_lite.circleback import CirclebackError, Meetings
    from tin_lite.integrations import CredentialCipher

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    cipher = CredentialCipher(settings.integration_credential_key.get_secret_value())
    meetings = Meetings(database, cipher, None)
    try:
        if args.action == "set-up":
            if not args.member:
                raise SystemExit("--member is required: the Clerk user ID files are committed as")
            token = await meetings.set_up(args.project_id, args.member)
            url = f"{settings.switchboard_public_url.rstrip('/')}/webhooks/circleback/{token}"
            print("Paste this into Circleback's webhook step; it is shown only now:")
            print(url)
            print("Any address set up before for this project stops working.")
        elif args.action == "secret":
            source = args.secret_file.read_text() if args.secret_file else sys.stdin.read()
            await meetings.set_secret(args.project_id, source)
            print("Signing secret stored" if source.strip() else "Signing secret removed")
        elif args.action == "tasks":
            if args.switch is None:
                raise SystemExit("say on or off")
            await meetings.set_tasks(args.project_id, args.switch == "on")
            print(f"Tasks from calls: {args.switch}")
        else:
            print(json.dumps(await meetings.status(args.project_id), indent=2, default=str))
    except CirclebackError as refusal:
        raise SystemExit(str(refusal)) from None
    finally:
        await database.close()


async def _search_indexing(args) -> None:
    """Operator-only: open a Search Console property to a project, queue pages for indexing,
    or read the queue and the worker (search_indexing.py)."""
    from tin_lite.search_indexing import SearchIndexing, SearchIndexingError

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    service = SearchIndexing(database.pool)
    try:
        if args.action == "property":
            if not args.values:
                print("\n".join(await service.properties(args.project_id)) or "no properties")
                return
            for value in args.values:
                prop = await service.set_property(args.project_id, value, remove=args.remove)
                print(f"{'removed' if args.remove else 'opened'} {prop} for {args.project_id}")
        elif args.action == "request":
            rows = await service.request(
                args.project_id,
                args.values,
                requested_by="operator-cli",
                source="cli",
                recrawl=args.recrawl,
            )
            print(json.dumps(rows, indent=2))
        else:
            rows = await service.recent(args.project_id, args.values or None)
            worker = await service.worker_status()
            print(json.dumps({"worker": worker, "requests": rows}, indent=2))
    except SearchIndexingError as exc:
        raise SystemExit(str(exc)) from None
    finally:
        await database.close()


async def _console(args) -> None:
    """Operator-only: open a Bing site or Business Hub listing to a project, queue a read or
    an action, or read the jobs and the workers (console_jobs.py)."""
    from tin_lite.console_jobs import SOURCES, ConsoleError, ConsoleJobs

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    service = ConsoleJobs(database.pool)
    try:
        if args.action == "site":
            if not args.values:
                print(json.dumps(await service.sites(args.project_id, args.source), indent=2))
                return
            for value in args.values:
                site = await service.set_site(
                    args.project_id, args.source, value, remove=args.remove
                )
                print(
                    f"{'removed' if args.remove else 'opened'} {args.source} {site} for "
                    f"{args.project_id}"
                )
        elif args.action == "ask":
            if not args.values:
                raise SystemExit("ask needs the report or action name, then page addresses")
            name, *rest = args.values
            ask_args: dict = {}
            if args.days:
                ask_args["days"] = args.days
            if name == "submit_sitemap":
                ask_args["sitemap"] = rest[0] if rest else ""
            elif rest:
                ask_args["urls"] = rest
            job = await service.ask(
                args.project_id,
                args.source,
                name,
                requested_by="operator-cli",
                asked_by="cli",
                site=args.site,
                args=ask_args,
                fresh=args.fresh,
            )
            print(json.dumps(job, indent=2))
        else:
            workers = {source: await service.worker_status(source) for source in SOURCES}
            jobs = await service.recent(args.project_id, source=args.source)
            print(json.dumps({"workers": workers, "jobs": jobs}, indent=2))
    except ConsoleError as exc:
        raise SystemExit(str(exc)) from None
    finally:
        await database.close()


async def _rb2b_alerts(
    project_id: UUID,
    *,
    member: str | None,
    name: str | None,
    slack_user: str | None,
    pages: str | None,
) -> None:
    """Operator-only: who sends a managed client's visitor alert requests (a project member's
    Clerk user ID, or none), their first name and Slack user in Tin's workspace, and the path
    prefixes that make a good fit's or a company's visit worth a post (comma-separated, or all).
    An option left out keeps its value."""
    import re

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        row = await database.pool.fetchrow(
            "SELECT * FROM rb2b_hooks WHERE project_id = $1", project_id
        )
        if row is None:
            raise SystemExit(f"project {project_id} has no RB2B address; set it up on Integrations")
        values = {
            "member": row["alert_member"],
            "name": row["alert_member_name"],
            "slack": row["alert_slack_user_id"],
            "pages": row["alert_pages"],
        }
        if member is not None:
            member = member.strip()
            if member.lower() == "none":
                values.update(member=None, name="", slack=None)
            else:
                if not await database.has_project_access(
                    project_id=project_id, clerk_user_id=member
                ):
                    raise SystemExit(f"{member} is not a member of project {project_id}")
                values["member"] = member
        if name is not None:
            values["name"] = name.strip()[:60]
        if slack_user is not None:
            slack_user = slack_user.strip()
            if slack_user.lower() == "none":
                slack_user = None
            elif not re.fullmatch(r"[UW][A-Z0-9]{1,31}", slack_user):
                raise SystemExit(f"{slack_user} is not a Slack user ID (like U0C9QKW28PP)")
            values["slack"] = slack_user
        if pages is not None:
            if pages.strip().lower() == "all":
                values["pages"] = None
            else:
                listed = [page.strip() for page in pages.split(",") if page.strip()]
                if not listed or any(not page.startswith("/") for page in listed):
                    raise SystemExit("give path prefixes that start with /, comma-separated")
                values["pages"] = listed[:50]
        if values["member"] and not values["name"]:
            raise SystemExit("give the sender's first name with --name, as the posts say it")
        await database.pool.execute(
            """UPDATE rb2b_hooks SET alert_member = $2, alert_member_name = $3,
                   alert_slack_user_id = $4, alert_pages = $5
               WHERE project_id = $1""",
            project_id,
            values["member"],
            values["name"] or "",
            values["slack"],
            values["pages"],
        )
    finally:
        await database.close()
    sender = values["name"] or "nobody"
    print(f"Visitor alerts of project {project_id}: requests from {sender}")
    if values["member"]:
        print("Their LinkedIn sending must be on, with cloud reading, for requests to go out")
    shown = ", ".join(values["pages"]) if values["pages"] is not None else "every page"
    print(f"Pages that count for good fits and company visits: {shown}")


async def _intel_world_enable(created_by: str, *, paused: bool) -> None:
    """Operator-only: the world feed as a saved workflow on the host project, scheduled daily
    at 06:00 UTC. Idempotent: an existing active or paused configuration is kept."""
    from types import SimpleNamespace
    from uuid import uuid4

    from tin_lite import intel_world
    from tin_lite.project_workflow_operations import sync_project_workflow
    from tin_lite.workflow_inputs import normalize_workflow_inputs

    settings = get_settings()
    host = settings.intel_host_project_id
    if host is None:
        raise SystemExit("TIN_LITE_INTEL_HOST_PROJECT_ID is unset; set it to the host project")
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        if not await database.pool.fetchval(
            """SELECT true FROM project_memberships WHERE project_id = $1
               AND clerk_user_id = $2""",
            host,
            created_by,
        ):
            raise SystemExit(f"{created_by} is not a member of the host project {host}")
        existing = [
            item
            for item in await database.list_project_workflows(project_id=host)
            if item.workflow_id == intel_world.WORKFLOW_ID
            and item.status in {"active", "paused", "pending"}
        ]
        if existing:
            print(
                f"intel.world is already saved on {host}: {existing[0].id} ({existing[0].status})"
            )
            return
        workflow = await database.get_workflow(intel_world.WORKFLOW_ID)
        if workflow is None or workflow.current_commit_sha is None:
            raise SystemExit("intel.world is not published here; run tin-lite sync-builtins first")
        configured = await database.create_project_workflow(
            project_id=host,
            workflow_id=workflow.id,
            definition_commit_sha=workflow.current_commit_sha,
            name="World stories",
            inputs=normalize_workflow_inputs(
                schema=workflow.definition["input_schema"],
                project_id=host,
                inputs=intel_world.saved_inputs(),
            ),
            input_schema=workflow.definition["input_schema"],
            schedule={
                "cadence": "daily",
                "weekdays": [],
                "months": [],
                "local_time": intel_world.SCHEDULE_TIME,
                "timezone": "UTC",
            },
            request_id=uuid4(),
            created_by_clerk_user_id=created_by,
            pinned_definition=workflow.definition,
        )
        temporal = await Client.connect(
            settings.temporal_endpoint,
            namespace=settings.temporal_namespace,
            api_key=settings.temporal_api_key.get_secret_value(),
            tls=True,
        )
        configured = await sync_project_workflow(
            runtime=SimpleNamespace(database=database, temporal=temporal),
            settings=settings,
            configured=configured,
            paused=paused,
        )
    finally:
        await database.close()
    print(
        f"intel.world saved on {host}: {configured.id} ({configured.status}), "
        f"daily {intel_world.SCHEDULE_TIME} UTC"
    )
    if not settings.intel_world_slack_channel:
        print("TIN_LITE_INTEL_WORLD_SLACK_CHANNEL is unset here, so the summary is not posted")


async def _intel_channel(
    project_id: UUID, channel: str, name: str, *, client_slack: bool = False
) -> None:
    """Operator-only: the channel a managed client's daily brief posts to, or `none` to stop
    posting it. The channel is in Tin's Slack (the host project's connection), or with
    `client_slack` in the client's own workspace, posted through the client project's Slack
    connection."""
    import re

    from tin_lite.integrations import SLACK_PROVIDER

    channel = channel.strip()
    clear = channel.lower() == "none"
    if not clear and not re.fullmatch(r"[A-Z0-9]{1,32}", channel):
        raise SystemExit(f"{channel} is not a Slack channel ID (like C0CH02TLTQ8), or none")
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        if await database.get_project(project_id) is None:
            raise SystemExit(f"project {project_id} does not exist")
        via_client = client_slack and not clear
        if via_client:
            connection = await database.get_integration_connection(
                project_id=project_id, provider_key=SLACK_PROVIDER
            )
            if connection is None or connection.status != "connected":
                raise SystemExit(f"project {project_id} has no connected Slack of its own")
        await database.pool.execute(
            """INSERT INTO intel_projects
                   (project_id, slack_channel_id, slack_channel_name, slack_via_client)
               VALUES ($1, $2, $3, $4)
               ON CONFLICT (project_id) DO UPDATE SET slack_channel_id = EXCLUDED.slack_channel_id,
                   slack_channel_name = EXCLUDED.slack_channel_name,
                   slack_via_client = EXCLUDED.slack_via_client, updated_at = now()""",
            project_id,
            None if clear else channel,
            "" if clear else name.strip().removeprefix("#")[:100],
            via_client,
        )
    finally:
        await database.close()
    if clear:
        print(f"the daily brief of project {project_id} is no longer posted to Slack")
        return
    where = "the client's own Slack" if via_client else "Tin's Slack"
    print(f"the daily brief of project {project_id} posts to {name or channel} in {where}")
    if not via_client and settings.intel_host_project_id is None:
        print("TIN_LITE_INTEL_HOST_PROJECT_ID is unset here, so nothing posts until it is set")


async def _intel_x_list(project_id: UUID, list_id: str) -> None:
    """Operator-only: the one X List, owned by Tin's own X account, a managed client's daily
    brief reads through that account's web session (x_web.py), or `none` to stop reading X."""
    from tin_lite import intel_store

    list_id = list_id.strip()
    clear = list_id.lower() == "none"
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        if await database.get_project(project_id) is None:
            raise SystemExit(f"project {project_id} does not exist")
        try:
            await intel_store.set_x_list(
                database.pool, project_id=project_id, list_id=None if clear else list_id
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
    finally:
        await database.close()
    if clear:
        print(f"the daily brief of project {project_id} no longer reads an X List")
        return
    print(f"the daily brief of project {project_id} reads X List {list_id}")
    if not x_web.configured(settings):
        print("TIN_LITE_X_WEB_AUTH_TOKEN/CT0 are unset here, so X isn't read until they are set")
        return
    for line in await _x_web_list_lines(x_web.reader(settings), [(project_id, list_id)]):
        print(line)


async def _intel_x_seed(project_id: UUID) -> None:
    """Operator-only: continue a client's X List seeding that stopped, today, when no other
    client's List was seeded today (intel_x_seed)."""
    from tin_lite import intel_x_seed

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        temporal = await Client.connect(
            settings.temporal_endpoint,
            namespace=settings.temporal_namespace,
            api_key=settings.temporal_api_key.get_secret_value(),
            tls=True,
        )
        print(await intel_x_seed.resume(database, temporal, settings, project_id))
    finally:
        await database.close()


async def _intel_blocked(days: int) -> None:
    """Operator-only: the client sources that refused Tin's servers in the last `days` days of
    daily intelligence, worst first: what a residential proxy would be judged by."""
    from tin_lite.intel_sources_tools import blocked

    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        rows = await database.pool.fetch(
            """SELECT f.project_id, p.name AS project, f.day, f.source_status
               FROM intel_fetches f LEFT JOIN projects p ON p.id = f.project_id
               WHERE f.day >= (now() AT TIME ZONE 'utc')::date - $1::int
               ORDER BY f.day""",
            days,
        )
    finally:
        await database.close()
    found: dict[tuple[str, str], dict] = {}
    runs: dict[str, int] = {}
    for row in rows:
        project = row["project"] or "world"
        runs[project] = runs.get(project, 0) + 1
        statuses = row["source_status"]
        if isinstance(statuses, str):
            statuses = json.loads(statuses)
        for status in statuses or []:
            if not isinstance(status, dict) or not blocked(status):
                continue
            key = (project, str(status.get("id")))
            entry = found.setdefault(key, {"days": 0, "last": None, "http": None, "error": ""})
            entry["days"] += 1
            entry["last"] = row["day"].isoformat()
            entry["http"] = status.get("http")
            entry["error"] = str(status.get("error") or "")[:120]
    if not found:
        print(f"no source refused Tin's servers in the last {days} days ({len(rows)} runs)")
        return
    for (project, source), entry in sorted(found.items(), key=lambda kv: -kv[1]["days"]):
        print(
            f"{project}\t{source}\t{entry['days']}/{runs[project]} runs\tlast {entry['last']}"
            f"\t{entry['http'] or '-'}\t{entry['error']}"
        )


async def _x_web_list_lines(web, lists) -> list[str]:
    """One line per (project, List): whether the reader account owns it and can read it."""
    account = await web.account()
    lines = []
    for project_id, list_id in lists:
        info = await web.list_info(list_id)
        if info is None:
            lines.append(f"{project_id} List {list_id}: X won't show it to @{account['username']}")
        elif info["owner_id"] != account["id"]:
            lines.append(f"{project_id} List {list_id}: not owned by @{account['username']}")
        else:
            page = await web.list_page(list_id)
            newest = page["posts"][0]["created_at"] if page["posts"] else "-"
            lines.append(
                f"{project_id} List {list_id}: owned, {info['member_count']} members, "
                f"{len(page['posts'])} posts on its first page, newest {newest}"
            )
    return lines


async def _x_web_check() -> None:
    """Operator-only: the X reader session, every managed client's List, and one search."""
    settings = get_settings()
    web = x_web.reader(settings)
    if web is None:
        raise SystemExit("TIN_LITE_X_WEB_AUTH_TOKEN/CT0 are unset here")
    try:
        account = await web.account()
        print(f"reader session: @{account['username']} ({account['id']})")
        database = Database(settings.runtime_dsn)
        await database.connect()
        try:
            rows = await database.pool.fetch(
                "SELECT project_id, x_list_id FROM intel_projects WHERE x_list_id IS NOT NULL "
                "ORDER BY project_id"
            )
        finally:
            await database.close()
        for line in await _x_web_list_lines(web, [(r["project_id"], r["x_list_id"]) for r in rows]):
            print(line)
        found = await web.search("data engineering lang:en", 10)
        print(f"search: {len(found['posts'])} posts")
    except x_web.XWebError as exc:
        hint = ". Open X signed in as the reader account and pass its check" if exc.verify else ""
        raise SystemExit(f"X reader {exc.kind}: {exc}{hint}") from None


async def _rollouts(run_id: UUID, *, out: Path | None, trace: bool, max_output_chars: int) -> None:
    """Operator-only read path for captured Codex rollouts; never a product surface."""
    settings = get_settings()
    database = Database(settings.runtime_dsn)
    await database.connect()
    try:
        rollouts = await database.list_run_rollouts(run_id)
        if not rollouts:
            raise SystemExit(f"no rollouts captured for run {run_id}")
        print(
            "id generation stage attempt sandbox_id filename size_bytes stored_bytes "
            "truncated redactions created_at"
        )
        for rollout in rollouts:
            print(
                f"{rollout.id} {rollout.generation} {rollout.stage} {rollout.activity_attempt} "
                f"{rollout.sandbox_id} {rollout.filename} {rollout.size_bytes} "
                f"{rollout.stored_bytes} {rollout.truncated} {rollout.redactions} "
                f"{rollout.created_at.isoformat()}"
            )
        if out is None and not trace:
            return
        for rollout in rollouts:
            if parse_rollout_filename(rollout.filename) is None:
                raise SystemExit(f"refusing to handle rollout {rollout.id}: unexpected filename")
            loaded = await database.read_run_rollout(rollout.id)
            if loaded is None:
                continue
            _, content = loaded
            if out is not None:
                directory = out / (
                    f"{rollout.generation}-{rollout.stage}-attempt{rollout.activity_attempt}-"
                    f"{rollout.sandbox_id}"
                )
                directory.mkdir(parents=True, exist_ok=True)
                target = directory / rollout.filename
                target.write_bytes(content)
                print(f"wrote {target}")
            if trace:
                print(f"=== {rollout.filename} (thread {rollout.thread_id}) ===")
                for line in render_rollout_trace(content, max_output_chars=max_output_chars):
                    print(line)
    finally:
        await database.close()


async def _validate_community(
    root: Path | None, private: bool = False, package: str | None = None
) -> None:
    try:
        results = await validate_all(root, private=private, only=package)
    except (ValueError, OSError) as error:
        print(f"FAIL  {error}")
        raise SystemExit(1) from None
    if not results:
        print("No contributed workflow packages found.")
        return
    failed = 0
    for package, error in results:
        if error is None:
            print(f"ok    {package.key}")
            continue
        failed += 1
        print(f"FAIL  {package.key}")
        print(f"      {error}")
        if isinstance(error, PrivateCopyError):
            print(
                "      The public package is valid. For a private test run, change this in"
                f" your {private_key(package.key)} copy only."
            )
        else:
            print(f"      Fix it in {package.path}, then run this command again.")
    print(f"\n{len(results) - failed} of {len(results)} packages are valid.")
    if failed:
        raise SystemExit(1)


def _serve() -> None:
    from tin_lite.main import app  # imported here: building the app reads settings
    from tin_lite.serving import DrainingServer

    settings = get_settings()

    async def drain_worker() -> None:
        # Whatever this slot still does needs few connections; the next release needs its own.
        runtime = getattr(app.state, "runtime", None)
        if runtime is not None:
            try:
                await runtime.database.retire_to()
            except Exception:
                logger.exception("Could not move to a smaller database pool; keeping the pool")
        # A web-only process never ran the worker or the loops; there is nothing more to drain.
        if getattr(settings, "web_only", False):
            return
        loops = getattr(app.state, "background_loops", [])
        for task in loops:
            task.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        if runtime is not None:
            await runtime.worker.shutdown()

    # OAuth providers return short-lived authorization codes in callback query
    # strings. Uvicorn's generic access logger includes the full query string;
    # disable it and retain only deliberate application-level event logging.
    config = uvicorn.Config(
        app,
        host="0.0.0.0",  # noqa: S104
        port=getattr(settings, "port", 8000),
        access_log=False,
        # Persistent MCP/SSE connections must not hold shutdown until systemd
        # kills the process. This applies after the worker drain below. An intake slot
        # sets it long enough for its relay requests to finish (activate_release.sh).
        timeout_graceful_shutdown=getattr(settings, "http_drain_seconds", 20),
    )
    DrainingServer(
        config,
        drain=drain_worker,
        # The worker cancels activities at its graceful timeout; the margin covers
        # reporting their results and stopping the pollers.
        drain_timeout=settings.worker_graceful_shutdown_seconds + 60,
        # SIGUSR1 from a deploy: the same drain, but HTTP keeps serving until the
        # SIGTERM that follows once Caddy points at the next release.
        hand_over=drain_worker,
    ).run()


def main() -> None:
    parser = argparse.ArgumentParser(prog="tin-lite")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    commands.add_parser("sync-builtins")
    commands.add_parser("serve")
    commands.add_parser(
        "replay-check",
        help="replay the open workflows against this release (exit 1 if any would not replay)",
    )
    schedule_timeouts = commands.add_parser(
        "repair-schedule-timeouts", help="remove legacy 24-hour dispatcher deadlines"
    )
    schedule_timeouts.add_argument(
        "--apply", action="store_true", help="update stored schedules (default: dry run)"
    )
    community = commands.add_parser(
        "validate-community", help="check the contributed workflow packages in this checkout"
    )
    community.add_argument(
        "--root", type=Path, help="checkout to read instead of the one this package lives in"
    )
    community.add_argument(
        "--private",
        action="store_true",
        help="also check that each package activates as a custom.* private workflow",
    )
    community.add_argument("--package", help="check only the package with this key")
    project = commands.add_parser("create-project")
    project.add_argument("--name", required=True)
    project.add_argument("--repo-id", required=True)
    access = commands.add_parser("grant-project-access")
    access.add_argument("--project-id", required=True, type=UUID)
    access.add_argument("--clerk-user-id", required=True)
    workspace_access = commands.add_parser("grant-workspace-access")
    workspace_access.add_argument("--workspace-id", required=True, type=UUID)
    workspace_access.add_argument("--clerk-user-id", required=True)
    funding = commands.add_parser(
        "set-billing-funding",
        help="bill a managed client's workspace by invoice (no credits needed), or by credits",
    )
    funding.add_argument("--workspace-id", required=True, type=UUID)
    funding.add_argument("--funding", required=True, choices=("invoiced", "prepaid"))
    funding.add_argument("--reason", required=True, help="kept in the audit trail")
    funding.add_argument("--operator", default=getpass.getuser(), help="defaults to your login")
    invoice = commands.add_parser(
        "record-invoice-payment",
        help="record an invoice an invoiced workspace paid outside Stripe",
    )
    invoice.add_argument("--workspace-id", required=True, type=UUID)
    invoice.add_argument("--amount-usd", required=True, help="such as 412.50")
    invoice.add_argument("--reference", required=True, help="the invoice number; one entry each")
    grant = commands.add_parser(
        "grant-credits",
        help="give a Tin user promotional credits, such as a hackathon's (one grant per reference)",
    )
    grant.add_argument("--email", required=True, help="the email the person signs in to Tin with")
    grant.add_argument("--amount-usd", required=True, help="such as 300")
    grant.add_argument(
        "--reference", required=True, help="such as hackathon:<slug>:<github user>; one grant each"
    )
    grant.add_argument("--allow-large", action="store_true", help="allow a grant above $1000")
    campaign = commands.add_parser(
        "promo-campaign",
        help="open or change a promotion people claim from their sign-up link, such as a "
        "hackathon's; a new one needs --name, --amount-usd, --max-claims and --gate",
    )
    campaign.add_argument("--slug", required=True, help="the ?promo= value, such as rlc-hacks")
    campaign.add_argument("--name", help="shown to the person, such as RLC Hacks")
    campaign.add_argument("--amount-usd", help="credits per person, such as 300")
    campaign.add_argument("--max-claims", type=int, help="grants beyond this wait for review")
    campaign.add_argument(
        "--gate",
        choices=("list", "open"),
        help="list: only emails on promo-participants are granted; open: anyone signed in",
    )
    campaign.add_argument(
        "--confirmed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="the sponsorship is confirmed; grants wait until it is",
    )
    campaign.add_argument("--opens", help="ISO time with offset; claims before it are refused")
    campaign.add_argument("--closes", help="ISO time with offset; claims after it are refused")
    campaign.add_argument("--allow-large", action="store_true", help="allow above $1000")
    participants = commands.add_parser(
        "promo-participants",
        help="add an organizer's participant list (any file with email addresses) to a promotion",
    )
    participants.add_argument("--slug", required=True)
    participants.add_argument("--file", required=True, type=Path)
    claim_list = commands.add_parser(
        "promo-claims", help="list a promotion's claims, one JSON line each, with emails"
    )
    claim_list.add_argument("--slug", required=True)
    decide = commands.add_parser(
        "promo-decide",
        help="approve a held claim past the list and cap, or refuse it",
    )
    decide.add_argument("--slug", required=True)
    decide.add_argument("--email", required=True)
    decide.add_argument("decision", choices=("approve", "refuse"))
    visibility = commands.add_parser(
        "import-ai-visibility",
        help="store a week's AI Visibility report for a project (replaces that week's)",
    )
    visibility.add_argument("--project-id", required=True, type=UUID)
    visibility.add_argument("--file", required=True, type=Path, help="the week's report JSON")
    circleback = commands.add_parser(
        "circleback",
        help="a project's Circleback webhook: set-up (new address), secret (from stdin), status, "
        "tasks on|off (file each call's tasks on the Work board)",
    )
    circleback.add_argument("action", choices=("set-up", "secret", "status", "tasks"))
    circleback.add_argument("project_id", type=UUID)
    circleback.add_argument(
        "switch", nargs="?", choices=("on", "off"), help="tasks: file each call's tasks or not"
    )
    circleback.add_argument("--member", help="set-up: the Clerk user ID files are committed as")
    circleback.add_argument(
        "--secret-file", type=Path, help="secret: read the signing secret from this file"
    )
    rb2b_channel = commands.add_parser(
        "rb2b-channel",
        help="post a managed client's RB2B visitors to a channel in Tin's Slack (or none)",
    )
    rb2b_channel.add_argument("project_id", type=UUID)
    rb2b_channel.add_argument("channel", help="the Slack channel ID, or none to stop posting")
    rb2b_channel.add_argument("--name", default="", help="the channel's name, for reading")
    notifications_channel = commands.add_parser(
        "notifications-channel",
        help="a managed client's notifications channel in Tin's Slack (or none)",
    )
    notifications_channel.add_argument("project_id", type=UUID)
    notifications_channel.add_argument("channel", help="the Slack channel ID, or none to clear")
    notifications_channel.add_argument("--name", default="", help="the channel's name, for reading")
    notifications_channel.add_argument(
        "--daily-post",
        choices=("on", "off"),
        default=None,
        help="one post each morning in place of the accept posts, evening digest and "
        "campaign summary",
    )
    main_channel = commands.add_parser(
        "main-channel",
        help="a managed client's main channel in Tin's Slack, who is tagged and what posts",
    )
    main_channel.add_argument("project_id", type=UUID)
    main_channel.add_argument("channel", help="the Slack channel ID, or none to clear")
    main_channel.add_argument("--name", default="", help="the channel's name, for reading")
    main_channel.add_argument(
        "--tag", default=None, help="the Slack user ID messages are addressed to, or none"
    )
    main_channel.add_argument(
        "--posts",
        default=None,
        help="the messages to post, comma-separated: new_lead, asked; or none",
    )
    slack_user = commands.add_parser(
        "slack-user",
        help="a teammate's Slack user in Tin's Slack, tagged on leads from their LinkedIn",
    )
    slack_user.add_argument("member", help="the teammate's Clerk user ID")
    slack_user.add_argument("slack_user", help="the Slack user ID, or none to clear")
    hidden_files = commands.add_parser(
        "hidden-files",
        help="hide older versions of a project's files from its members",
    )
    hidden_actions = hidden_files.add_subparsers(dest="action", required=True)
    for action, summary in (
        ("add", "hide files, or change the date of a pattern already hidden"),
        ("list", "what the project hides"),
        ("remove", "show the files of a pattern again"),
    ):
        hidden_action = hidden_actions.add_parser(action, help=summary)
        hidden_action.add_argument("project_id", type=UUID)
        if action == "list":
            continue
        hidden_action.add_argument(
            "pattern", help="a path, a folder ending in /, or a quoted glob whose * crosses folders"
        )
        if action == "add":
            hidden_action.add_argument(
                "--before",
                help="hide only versions last changed before this date (2026-05-01, UTC) or time "
                "with its offset; without it every version is hidden",
            )
    rb2b_alerts = commands.add_parser(
        "rb2b-alerts",
        help="who sends a managed client's visitor alert requests, and which pages count",
    )
    rb2b_alerts.add_argument("project_id", type=UUID)
    rb2b_alerts.add_argument("--member", help="the sender's Clerk user ID, or none")
    rb2b_alerts.add_argument("--name", help="the sender's first name, as the posts say it")
    rb2b_alerts.add_argument("--slack-user", help="the sender's Slack user ID in Tin's workspace")
    rb2b_alerts.add_argument(
        "--pages", help="path prefixes that count, comma-separated (/pricing/,/learn/), or all"
    )
    search_indexing = commands.add_parser(
        "search-indexing",
        help="ask Google to index pages through the operator's Search Console worker",
    )
    search_indexing.add_argument("action", choices=["property", "request", "status"])
    search_indexing.add_argument("project_id", type=UUID)
    search_indexing.add_argument(
        "values",
        nargs="*",
        help="property: sc-domain:example.com or https://www.example.com/ (none lists them); "
        "request/status: page addresses",
    )
    search_indexing.add_argument("--remove", action="store_true", help="property: close it")
    search_indexing.add_argument(
        "--recrawl", action="store_true", help="request: ask even if the page is on Google"
    )
    console = commands.add_parser(
        "console",
        help="read Bing Webmaster Tools and ChatGPT Business Hub through the console worker",
    )
    console.add_argument("action", choices=["site", "ask", "status"])
    console.add_argument("source", choices=["bing", "chatgpt"])
    console.add_argument("project_id", type=UUID)
    console.add_argument(
        "values",
        nargs="*",
        help="site: https://www.example.com/ (Bing) or example.com (Business Hub), none lists "
        "them; ask: a report or action name, then page addresses or the sitemap",
    )
    console.add_argument("--remove", action="store_true", help="site: close it")
    console.add_argument("--site", help="ask: which opened site, when there are several")
    console.add_argument("--days", type=int, help="ask: the report's period")
    console.add_argument("--fresh", action="store_true", help="ask: don't reuse a recent read")
    intel_world_cmd = commands.add_parser(
        "intel-world", help="daily intelligence's world feed on the host project"
    )
    intel_world_cmd.add_argument("action", choices=["enable"])
    intel_world_cmd.add_argument(
        "--created-by", required=True, help="the host project member the schedule starts as"
    )
    intel_world_cmd.add_argument(
        "--paused", action="store_true", help="save the schedule paused (run it on demand)"
    )
    intel_channel = commands.add_parser(
        "intel-channel",
        help="post a managed client's daily brief to a channel in Tin's Slack (or none)",
    )
    intel_channel.add_argument("project_id", type=UUID)
    intel_channel.add_argument("channel", help="the Slack channel ID, or none to stop posting")
    intel_channel.add_argument("name", nargs="?", default="", help="the channel's name")
    intel_channel.add_argument(
        "--client-slack",
        action="store_true",
        help="post through the client project's own Slack connection (a channel in its workspace)",
    )
    intel_x_list = commands.add_parser(
        "intel-x-list",
        help="pin the X List (on Tin's X account) a managed client's daily brief reads (or none)",
    )
    intel_x_list.add_argument("project_id", type=UUID)
    intel_x_list.add_argument("list_id", help="the X List ID, or none to stop reading X")
    intel_x_seed = commands.add_parser(
        "intel-x-seed",
        help="continue a client's stopped X List seeding today (one seeding a day across Tin)",
    )
    intel_x_seed.add_argument("project_id", type=UUID)
    intel_blocked = commands.add_parser(
        "intel-blocked",
        help="client sources that refused Tin's servers in daily intelligence's recent runs",
    )
    intel_blocked.add_argument("--days", type=int, default=7)
    commands.add_parser(
        "x-web-check",
        help="check the X reader session, every managed client's X List, and one X search",
    )
    rollouts = commands.add_parser(
        "rollouts", help="list, export, or print the Codex rollouts captured for a run"
    )
    rollouts.add_argument("run_id", type=UUID)
    rollouts.add_argument("--out", type=Path, help="directory to write the .jsonl files into")
    rollouts.add_argument("--trace", action="store_true", help="print a readable transcript")
    rollouts.add_argument("--max-output-chars", type=int, default=2000)
    args = parser.parse_args()
    if args.command == "migrate":
        asyncio.run(_migrate())
    elif args.command == "sync-builtins":
        asyncio.run(_sync_builtins())
    elif args.command == "repair-schedule-timeouts":
        asyncio.run(_repair_schedule_timeouts(apply=args.apply))
    elif args.command == "validate-community":
        asyncio.run(_validate_community(args.root, args.private, args.package))
    elif args.command == "serve":
        _serve()
    elif args.command == "replay-check":
        raise SystemExit(asyncio.run(_replay_check()))
    elif args.command == "create-project":
        asyncio.run(_create_project(args.name, args.repo_id))
    elif args.command == "grant-project-access":
        asyncio.run(_grant_project_access(args.project_id, args.clerk_user_id))
    elif args.command == "grant-workspace-access":
        asyncio.run(_grant_workspace_access(args.workspace_id, args.clerk_user_id))
    elif args.command == "set-billing-funding":
        asyncio.run(
            _set_billing_funding(
                args.workspace_id, args.funding, reason=args.reason, operator=args.operator
            )
        )
    elif args.command == "record-invoice-payment":
        asyncio.run(
            _record_invoice_payment(args.workspace_id, args.amount_usd, reference=args.reference)
        )
    elif args.command == "grant-credits":
        asyncio.run(
            _grant_credits(
                args.email,
                args.amount_usd,
                reference=args.reference,
                allow_large=args.allow_large,
            )
        )
    elif args.command in ("promo-campaign", "promo-participants", "promo-claims", "promo-decide"):
        asyncio.run(_promo(args))
    elif args.command == "import-ai-visibility":
        asyncio.run(_import_ai_visibility(args.project_id, args.file))
    elif args.command == "circleback":
        asyncio.run(_circleback(args))
    elif args.command == "rb2b-channel":
        asyncio.run(_rb2b_channel(args.project_id, args.channel, args.name))
    elif args.command == "notifications-channel":
        asyncio.run(
            _notifications_channel(args.project_id, args.channel, args.name, args.daily_post)
        )
    elif args.command == "main-channel":
        asyncio.run(_main_channel(args.project_id, args.channel, args.name, args.tag, args.posts))
    elif args.command == "slack-user":
        asyncio.run(_slack_user(args.member, args.slack_user))
    elif args.command == "hidden-files":
        asyncio.run(_hidden_files(args))
    elif args.command == "rb2b-alerts":
        asyncio.run(
            _rb2b_alerts(
                args.project_id,
                member=args.member,
                name=args.name,
                slack_user=args.slack_user,
                pages=args.pages,
            )
        )
    elif args.command == "search-indexing":
        asyncio.run(_search_indexing(args))
    elif args.command == "console":
        asyncio.run(_console(args))
    elif args.command == "intel-world":
        asyncio.run(_intel_world_enable(args.created_by, paused=args.paused))
    elif args.command == "intel-channel":
        asyncio.run(
            _intel_channel(args.project_id, args.channel, args.name, client_slack=args.client_slack)
        )
    elif args.command == "intel-x-list":
        asyncio.run(_intel_x_list(args.project_id, args.list_id))
    elif args.command == "intel-x-seed":
        asyncio.run(_intel_x_seed(args.project_id))
    elif args.command == "intel-blocked":
        asyncio.run(_intel_blocked(max(1, min(args.days, 60))))
    elif args.command == "x-web-check":
        asyncio.run(_x_web_check())
    elif args.command == "rollouts":
        asyncio.run(
            _rollouts(
                args.run_id,
                out=args.out,
                trace=args.trace,
                max_output_chars=args.max_output_chars,
            )
        )


if __name__ == "__main__":
    main()
