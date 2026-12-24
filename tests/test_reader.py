import sqlite3

import pytest

from countersign.policy import Policy
from countersign.reader import Reader, ReadRefused


@pytest.fixture
def reader(business, policy):
    return Reader(business, policy)


def test_sales_can_read_customers(reader, policy):
    result = reader.query(policy.role("sales"), "SELECT name FROM customers WHERE id = 1")
    assert result == {"columns": ["name"], "rows": [["Alice Moreau"]], "more_rows": False}


def test_a_with_query_is_allowed(reader, policy):
    sql = "WITH c AS (SELECT city FROM customers) SELECT count(*) FROM c"
    assert reader.query(policy.role("sales"), sql)["rows"][0][0] > 0


@pytest.mark.parametrize("sql", [
    "SELECT email FROM customers",
    "SELECT * FROM customers",
    "SELECT name FROM customers WHERE email LIKE 'a%'",
    "SELECT name FROM customers ORDER BY phone",
    "WITH c AS (SELECT email AS name FROM customers) SELECT name FROM c",
    "SELECT (SELECT max(email) FROM customers)",
])
def test_a_hidden_column_cannot_be_read_or_guessed_at(reader, policy, sql):
    with pytest.raises(ReadRefused, match="customers"):
        reader.query(policy.role("sales"), sql)


@pytest.mark.parametrize("sql", [
    "SELECT amount FROM invoices",
    "SELECT count(*) FROM invoices",
    "SELECT salary FROM staff_pay",
    "SELECT count(*) FROM staff_pay",
    "SELECT name FROM customers UNION SELECT name FROM staff_pay",
    "SELECT sql FROM sqlite_master",
])
def test_a_table_outside_the_role_cannot_be_read_or_counted(reader, policy, sql):
    with pytest.raises(ReadRefused):
        reader.query(policy.role("sales"), sql)


@pytest.mark.parametrize("sql", [
    "UPDATE customers SET status = 'paused'",
    "DELETE FROM customers",
    "INSERT INTO customers (name) VALUES ('x')",
    "DROP TABLE customers",
    "CREATE TABLE t (a)",
    "ATTACH DATABASE '/tmp/other.db' AS other",
    "PRAGMA table_info(staff_pay)",
    "PRAGMA writable_schema = ON",
    "VACUUM INTO '/tmp/copy.db'",
    "SELECT 1; DROP TABLE customers",
    "WITH x AS (SELECT 1) DELETE FROM customers",
    "BEGIN IMMEDIATE",
])
def test_nothing_but_a_single_read_gets_through(reader, policy, business, sql):
    before = business.read_bytes()
    with pytest.raises(ReadRefused):
        reader.query(policy.role("manager"), sql)
    assert business.read_bytes() == before


def test_the_file_itself_is_opened_read_only(reader):
    with reader.connect() as connection, pytest.raises(sqlite3.OperationalError, match="readonly"):
        connection.execute("DELETE FROM customers")


def test_a_runaway_query_is_stopped(reader, policy):
    sql = "SELECT count(*) FROM orders a, orders b, orders c, orders d, orders e, orders f, orders g, orders h"
    with pytest.raises(ReadRefused, match="too long"):
        reader.query(policy.role("sales"), sql)


@pytest.mark.parametrize("sql", ["SELECT randomblob(900000000)", "SELECT load_extension('x')"])
def test_risky_functions_are_refused(reader, policy, sql):
    with pytest.raises(ReadRefused):
        reader.query(policy.role("manager"), sql)


def test_long_answers_are_cut_and_say_so(business, tmp_path):
    path = tmp_path / "p.toml"
    path.write_text('[limits]\nrows = 3\n[tables]\norders = "id"\n[roles.a.read]\norders = ["id"]\n')
    policy = Policy.load(path)
    result = Reader(business, policy).query(policy.role("a"), "SELECT id FROM orders")
    assert len(result["rows"]) == 3 and result["more_rows"] is True


def test_two_columns_with_the_same_name_both_survive(reader, policy):
    sql = "SELECT c.id, o.id FROM customers c JOIN orders o ON o.customer_id = c.id LIMIT 1"
    result = reader.query(policy.role("sales"), sql)
    assert result["columns"] == ["id", "id"] and len(result["rows"][0]) == 2


def test_tables_lists_only_what_the_role_may_use(reader, policy):
    tables = {t["table"]: t for t in reader.tables(policy.role("sales"))}
    assert set(tables) == {"customers", "orders"}
    assert tables["customers"]["can_ask_to_change"] == ["city", "notes", "status"]
    assert "email" not in tables["customers"]["can_read"]


def test_describe_shows_types_and_rules_for_visible_columns_only(reader, policy):
    columns = reader.describe(policy.role("sales"), "customers")
    assert {"name": "id", "type": "INTEGER", "required": False} in columns
    assert "email" not in {c["name"] for c in columns}


def test_describe_refuses_hidden_tables_and_odd_names(reader, policy):
    for name in ["staff_pay", "customers); DROP TABLE customers; --"]:
        with pytest.raises(ReadRefused):
            reader.describe(policy.role("sales"), name)
