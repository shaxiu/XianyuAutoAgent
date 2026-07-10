import os
import sqlite3
from pathlib import Path
from typing import Union


DatabasePath = Union[str, os.PathLike]


def connect_database(db_path: DatabasePath) -> sqlite3.Connection:
    """Open a configured SQLite connection for the customer service store."""
    database_path = Path(db_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(str(database_path), timeout=5.0)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        connection.close()
        raise
    return connection
