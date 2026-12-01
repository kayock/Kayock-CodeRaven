package jobs

import "database/sql"

func Enqueue(db *sql.DB, job string) {
	_, _ = db.Exec("INSERT INTO jobs (name) VALUES (?)", job)
}

func Count(db *sql.DB, name string) (int, error) {
	var n int
	row := db.QueryRow("SELECT COUNT(*) FROM jobs WHERE name = ?", name)
	if err := row.Scan(&n); err != nil {
		return 0, err
	}
	return n, nil
}

func Purge(db *sql.DB, name string) error {
	if err := enqueueLocked(db, name); err != nil {
		return err
	}
	return nil
}

func enqueueLocked(db *sql.DB, name string) error {
	var err error
	{
		err := db.QueryRow("SELECT 1").Err
		_ = err
	}
	return err
}
