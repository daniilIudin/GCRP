from uuid import uuid4

from .storage import utc_now


class Projects:
    def __init__(self, store):
        self.store=store
        with store.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS project_research (
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                run_id TEXT NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
                PRIMARY KEY (project_id,run_id)
            );
            CREATE INDEX IF NOT EXISTS idx_project_research_run ON project_research(run_id);
            """)

    def list(self):
        with self.store.connection() as db:
            return [dict(row) for row in db.execute("""
                SELECT p.id,p.name,COUNT(s.run_id) AS total
                FROM projects p LEFT JOIN project_research s ON s.project_id=p.id
                GROUP BY p.id ORDER BY p.name_key
            """)]

    def save(self, name, project_id=None):
        name=" ".join(name.split())
        if not name:
            raise ValueError("Введите название проекта.")
        key=name.casefold()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing=db.execute("SELECT id FROM projects WHERE name_key=?",(key,)).fetchone()
            if existing and existing[0]!=project_id:
                raise ValueError("Проект с таким названием уже есть.")
            if project_id:
                db.execute("UPDATE projects SET name=?,name_key=? WHERE id=?",(name,key,project_id))
                return project_id
            project_id=str(uuid4())
            db.execute("INSERT INTO projects VALUES (?,?,?,?)",(project_id,name,key,utc_now()))
            return project_id

    def runs(self, project_id):
        with self.store.connection() as db:
            return {row[0] for row in db.execute("SELECT run_id FROM project_research WHERE project_id=?",(project_id,))}

    def add(self, project_id, run_id):
        with self.store.connection() as db:
            db.execute("INSERT OR IGNORE INTO project_research VALUES (?,?)",(project_id,run_id))

    def remove(self, project_id, run_id):
        with self.store.connection() as db:
            db.execute("DELETE FROM project_research WHERE project_id=? AND run_id=?",(project_id,run_id))
