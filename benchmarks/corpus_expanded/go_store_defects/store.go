package worker

import (
	"database/sql"
	"fmt"
)

func FindAccount(db *sql.DB, name string) (*Account, error) {
	rows, err := db.Query(fmt.Sprintf("SELECT id, owner FROM accounts WHERE owner = '%s'", name))
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var a Account
	if rows.Next() {
		if err := rows.Scan(&a.ID, &a.Owner); err != nil {
			return nil, err
		}
	}
	return &a, nil
}

type Account struct {
	ID    int
	Owner string
}

func Sum(accounts []Account) int {
	total := 0
	for _, a := range accounts {
		total += a.ID
	}
	return total
}

func Render(w io.Writer, name string) {
	fmt.Fprintf(w, "<h1>%s</h1>", name)
}
