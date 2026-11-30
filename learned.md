# Transferable lessons

Record concrete mistakes, blockers and reproducible lessons here as they arise. Do not duplicate todo.md or the specification.

- SQLite committed WAL transactions may not exist in the main database. A writable scratch copy with recovery sidecars, SQLite backup and integrity validation avoids silent loss; test interrupted writes rather than assume a closed database.
- A shared lifetime flock can be taken on a read-only descriptor; a root-only parent directory still prevents unprivileged access. Lock a stable inode before resolving installed code.
