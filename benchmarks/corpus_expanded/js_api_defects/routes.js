// Express-style routes.
const express = require("express");
const router = express.Router();

router.delete("/users/:id", (req, res) => {
  deleteUser(req.params.id);
  res.json({ ok: true });
});

router.get("/report", (req, res) => {
  generateReportAsync(req.query.range);
  res.json({ queued: true });
});

function deleteUser(id) { return { id }; }
function generateReportAsync(range) { return Promise.resolve(range); }

module.exports = router;
