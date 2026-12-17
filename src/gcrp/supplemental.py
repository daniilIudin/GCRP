from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from queue import SimpleQueue

from .archive import Cancelled
from .ingest import download_ids_table


def download_supplemental_tables(archive, plan, progress, save_result):
    """Overlap independent tables and publish their checkpoints on the caller thread."""
    if not plan:
        return
    width = min(archive.settings.tap_parallel_tables, len(plan))
    pending = iter(plan)
    events = SimpleQueue()
    remaining = {table: batches for table, _, _, batches in plan}
    planned_batches = remaining.copy()
    completed_batches = {}
    active = {}
    def download(table, ids, route):
        client = archive.independent_session()
        try:
            return download_ids_table(client, table, ids, selection_route=route,
                                      on_batch=lambda done, total: events.put((table, (done, total), None)))
        finally:
            client.session.close()

    with ThreadPoolExecutor(max_workers=width, thread_name_prefix="gcrp-tap") as executor:
        def fill_slots():
            while len(active) < width and (item := next(pending, None)) is not None:
                archive.check_active()
                table, ids, route, batches = item
                active[table] = (0, batches)
                future = executor.submit(copy_context().run, download, table, ids, route)
                future.add_done_callback(lambda result, table=table: events.put((table, None, result)))

        def report():
            progress("supplemental", batches_by_table=dict(active), remaining_product_batches=sum(remaining.values()),
                     supplemental_packages=(sum(completed_batches.values()), sum(planned_batches.values())))

        fill_slots()
        while active:
            report()
            table, batches, future = events.get()
            if future is None:
                active[table] = batches
                completed_batches[table] = batches[0]
                remaining[table] = batches[1] - batches[0]
                continue
            del active[table], remaining[table]
            error = future.exception()
            if isinstance(error, Cancelled):
                raise error
            if getattr(error, "status_code", None) == 429:
                width = 1
            if error is None:
                completed_batches[table] = planned_batches[table]
            save_result(table, future.result() if error is None else None, error)
            fill_slots()
        report()
