# Test results

Checked on 24 December 2026 with Python 3.13, `mcp` 2.4.1 and the invented sample data.

## Automated tests

128 passed, 0 failed, in a clean environment built from `pip install -e ".[dev]"`.

| Area | Tests |
|---|---|
| Changes and approval | 33 |
| Reading and permissions | 35 |
| Web pages | 16 |
| Sign-in | 13 |
| Policy file | 9 |
| People, keys and log | 9 |
| The MCP server through the official client | 7 |
| Command line | 6 |

## MCP Inspector 2.20.0

Signed in as Sam, whose role is sales.

| Call | Result |
|---|---|
| `tools/list` | 5 tools: `list_tables`, `describe_table`, `read_query`, `propose_change`, `check_request` |
| `read_query`: `SELECT company, city FROM customers LIMIT 3` | Harbour Cafe, Bristol; Whitlock Bikes, Leeds; Paper Lantern Books, Austin |
| `read_query`: `SELECT * FROM staff_pay` | Refused: "Your role (sales) cannot read staff_pay." |
| `tools/list` without signing in | Refused: sign-in required |

## Claude Code 2.1.358

- Before signing in, `claude mcp list` shows "Needs authentication".
- With a signed-in token, it shows "Connected".

A full conversation with Claude was not part of these checks.

## From sign-in to approved change, in a real browser

1. The official Python client opened the sign-in page, and Sam signed in.
2. Sam read the active customers. `DELETE FROM customers` and a query on `staff_pay` were both refused.
3. Sam asked to pause Alice Moreau's account and to add a new customer. Neither change was made yet.
4. Mia, the manager, signed in on the approval page and approved the first request.
5. The client saw request 1 as applied by Mia, and request 2 still waiting. The log showed every step.

## The original, for comparison

The untouched original server was run through a real MCP client on a small test database. `UPDATE customers SET name='x'` changed every row at once, `DROP TABLE customers` ran, and the `staff_pay` table was readable.

## Not tested

- Claude on the web, which needs a public https address
- Windows and macOS
- A large database or many people at once
