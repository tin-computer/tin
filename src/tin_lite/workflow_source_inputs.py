"""Project-bound provenance for legacy approved-source run receipts."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

from tin_lite.document_handoff import document_url


async def selected_run_sources(*, database, settings, run):
    """One run's sources, as `selected_sources` reads them."""
    return (await selected_sources(database=database, settings=settings, runs=[run])).get(
        run.id, {}
    )


async def selected_sources(*, database, settings, runs):
    """Each code run's sources by run ID: only metadata from the admission receipts, never
    source text. Every receipt is read at once, then every article's run, so a list costs two
    queries at most however many runs it holds."""
    runs = [run for run in runs if run.executor == "workflow.code"]
    if not runs:
        return {}
    from tin_lite import code_article_sources, code_evidence
    from tin_lite.approved_evidence import source_metadata

    receipts = await database.get_effects(
        [
            module.source_key(run.id)
            for run in runs
            for module in (code_evidence, code_article_sources)
        ]
    )
    found, articles = {}, {}
    for run in runs:
        found[run.id] = {}
        snapshot = _completed(receipts, code_evidence, run)
        if snapshot is not None:
            try:
                found[run.id] = source_metadata(snapshot)
            except (KeyError, TypeError, ValueError):
                pass
        article = _completed(receipts, code_article_sources, run)
        if article is not None:
            try:
                articles[run.id] = UUID(article["source_run_id"]), article
            except (KeyError, TypeError, ValueError):
                pass
    producers = (
        await database.get_runs(list({source_id for source_id, _ in articles.values()}))
        if articles
        else {}
    )
    for run in runs:
        sources = found[run.id]
        source_id, article = articles.get(run.id, (None, None))
        producer = producers.get(source_id)
        if producer is not None and producer.project_id == run.project_id:
            sources["approved_article"] = {
                "present": True,
                "run_id": str(source_id),
                "title": article.get("title") or "Approved article",
                "workflow_key": "content.generate",
                "artifact_path": article.get("source_path"),
                "revision": article.get("source_revision"),
                "sha256": article.get("source_sha256"),
                "created_at": producer.created_at.isoformat(),
            }
        for source in sources.values():
            if source.get("present") and source.get("run_id"):
                url = document_url(
                    settings, SimpleNamespace(id=source["run_id"], project_id=run.project_id)
                )
                source["read_url"] = source["review_url"] = url
    return found


def _completed(receipts, module, run):
    """The result of the run's finished receipt of this kind, or None."""
    receipt = receipts.get(module.source_key(run.id))
    if (
        receipt is not None
        and receipt.status == "completed"
        and receipt.operation == module.OPERATION
        and isinstance(receipt.result, dict)
    ):
        return receipt.result
    return None
