"""Reset one session and the Workstation stores selected by /clear."""

import shutil
from pathlib import Path
from tempfile import mkdtemp

from .session import Session
from .superior_tools import memory_workspace, storage_lock


def clear_session(session: Session, projects: set[Path]) -> str | None:
    state = session.state.resolve()
    identifier = session.data['id']
    paths = [state / 'events' / (identifier + '.jsonl'),
             state / 'superior' / 'token-optimizer',
             *(memory_workspace(state, project) for project in sorted(projects))]
    if any(not path.parent.resolve().is_relative_to(state) for path in [session.path, *paths]):
        raise ValueError('Najdena je povezava izven mape podatkov Workstationa. Brisanje je ustavljeno.')
    with storage_lock(state, exclusive=True):
        staging = Path(mkdtemp(prefix='.clear-', dir=state))
        previous = session.data
        moved = []
        try:
            for index, path in enumerate(paths):
                destination = staging / str(index)
                try:
                    path.replace(destination)
                except FileNotFoundError:
                    continue
                moved.append((path, destination))
            keep = ('version', 'id', 'model', 'cwd', 'name', 'created_at', 'plan_mode')
            session.data = {key: previous[key] for key in keep if key in previous}
            session.data.update(messages=[], pending=None)
            session.save()
        except BaseException:
            session.data = previous
            for path, destination in reversed(moved):
                destination.replace(path)
            staging.rmdir()
            raise
        try:
            shutil.rmtree(staging)
        except OSError:
            return f'Seja je izpraznjena, dokončno odstranjevanje podatkov iz {staging} pa ni uspelo.'
    return None
