// User database access.
const db = require("./db");

function findUser(name) {
  const sql = "SELECT * FROM users WHERE name = '" + name + "'";
  return db.query(sql);
}

function auditLog(actor, action) {
  db.query("INSERT INTO audit VALUES ('" + actor + "', '" + action + "')");
}

function goodQuery(id) {
  return db.query("SELECT * FROM users WHERE id = ?", [id]);
}

module.exports = { findUser, auditLog, goodQuery };
