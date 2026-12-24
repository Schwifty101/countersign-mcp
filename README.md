# Countersign

**Claude can read your business database, and has to ask a person before changing it.**

Countersign is an MCP server. It lets a team ask Claude questions about their own data, with three rules built in:

- **Reading is safe.** Questions run on a read-only connection, and each person sees only the tables and columns their role allows.
- **Everyone signs in as themselves.** Claude gets that person's permissions, never a shared admin login.
- **Changes need a yes.** Claude can only ask for a change. A manager sees the old and new values on a web page and approves or rejects it. Every question, request and decision is logged.

![The approval page](docs/approvals.png)

## Try it

You need Python 3.11 or newer. All the sample data is invented.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install .

mkdir demo && cd demo
countersign demo                 # makes the sample files and prints three access keys
countersign run
```

In a second terminal, connect Claude Code:

```bash
claude mcp add --transport http countersign http://localhost:8000/mcp
```

Start `claude`, type `/mcp`, choose `countersign` and sign in with Sam's key. Then ask:

- "Which customers are active?"
- "What do we pay our staff?" (Sam's role cannot see that table.)
- "Alice Moreau wants a break until February. Pause her account and add a note."

Open http://localhost:8000/approvals and sign in with Mia's key to approve the change. The log is on the same site.

Other MCP clients can connect to the same address. For Claude on the web, the server needs a public https address: `countersign run --url https://data.example.com`, behind a proxy that handles https.

## Use your own database

Put your SQLite file in a folder as `business.db`, copy in [`policy.toml`](src/countersign/policy.toml) and edit it to list your tables, roles and columns. Anything you leave out stays invisible. Then add people:

```bash
countersign add-person priya sales
countersign remove-person priya  # also cuts off the apps they connected
```

Try it on a copy of your database first.

## Where it comes from

Countersign is a rebuild of an open source project: the [SQLite reference server](https://github.com/modelcontextprotocol/servers-archived/tree/main/src/sqlite) from the Model Context Protocol project, which is now archived. The original is copyright Anthropic, PBC, and used under the MIT licence, whose notice is kept in [LICENSE](LICENSE). Countersign isn't made or endorsed by Anthropic.

The original is a good teaching example, and says how MCP works in one file. It wasn't meant to guard real business data. I kept the idea and three tool names, and rewrote the rest:

| | Original | Countersign |
|---|---|---|
| Reading | Any table, any column | Only what the person's role allows |
| Changing data | Claude runs `UPDATE`, `DELETE` or `DROP` directly | Claude asks, a person decides |
| Who is asking | Not known | Each person signs in (OAuth 2.1) |
| Record | No log for people to review | Log of every question, request and decision |
| Heavy queries | No limit | Row, time and size limits |
| Connection | One person, on their own computer | A shared server for a team |
| Tests | None in its package | 128 |

This is a portfolio project with invented data. It wasn't built for a client.

## How it stays safe

- The reading connection cannot write. SQLite itself checks every table and column a query touches, so clever SQL hits the same wall.
- There is no "approve" tool. Approval happens on a web page Claude has no access to, so text hidden in the database can't talk Claude into approving anything.
- A change and its log entry are saved together or not at all.
- If the row changed after the request was made, the request is marked out of date instead of overwriting newer data.
- Approvers can't approve their own requests, unless you allow it in the policy.
- Access keys and tokens are stored only as hashes.

## What it doesn't do yet

- It works with SQLite. PostgreSQL or MySQL would need a new reading and changing layer.
- Claude can change or add one row per request, and can't ask to delete.
- Sign-in uses access keys. A company with Google or Microsoft login should connect that instead.
- There is no rate limiting, so put it behind a proxy that has it before opening it to the internet.
- The database blocks edits to the log, but somebody with full access to the server's files could still get round that.

## Tests

```bash
pip install -e ".[dev]"
pytest
```

The tests start a real server and use the official MCP client, including the full sign-in. [What was checked by hand](docs/test-results.md) covers the MCP Inspector, Claude Code and a real browser.
