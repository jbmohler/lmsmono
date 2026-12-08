import calendar
import dataclasses
import datetime
import re
from typing import Any

import psycopg
import psycopg.rows
from litestar import Controller, Response, get
from litestar.exceptions import HTTPException, NotFoundException
from litestar.params import Parameter

from core.guards import require_capability
from core.responses import ColumnMeta, MultiRowResponse
from core.xlsx import FILL_ASSETS, FILL_SUBTOTAL, ReportSheet


# ---------------------------------------------------------------------------
# SQL Queries
# ---------------------------------------------------------------------------


def sql_balance_sheet_at_date() -> str:
    """Balance sheet at a given date, rolling P&L into retained earnings."""
    return """
        WITH balances AS (
            SELECT
                accounts.id,
                accounts.type_id,
                accounts.retearn_id,
                SUM(splits.sum) AS debit
            FROM hacc.accounts
            JOIN hacc.splits ON splits.account_id = accounts.id
            JOIN hacc.transactions ON transactions.tid = splits.stid
            WHERE transactions.trandate <= %(d)s
            GROUP BY accounts.id, accounts.type_id, accounts.retearn_id
        ), balsheet AS (
            SELECT
                CASE WHEN accounttypes.balance_sheet
                    THEN balances.id
                    ELSE ret.id
                END AS account_id,
                balances.debit
            FROM balances
            JOIN hacc.accounttypes ON accounttypes.id = balances.type_id
            LEFT OUTER JOIN hacc.accounts ret ON ret.id = balances.retearn_id
        )
        SELECT
            accounttypes.id AS atype_id,
            accounttypes.atype_name,
            accounttypes.sort AS atype_sort,
            accounttypes.debit AS debit_account,
            journals.id AS jrn_id,
            journals.jrn_name,
            accounts.id,
            accounts.acc_name,
            accounts.description,
            balsheet.debit
        FROM (
            SELECT balsheet.account_id, SUM(balsheet.debit) AS debit
            FROM balsheet
            GROUP BY balsheet.account_id
            HAVING SUM(balsheet.debit) <> 0.
        ) balsheet
        JOIN hacc.accounts ON accounts.id = balsheet.account_id
        JOIN hacc.accounttypes ON accounttypes.id = accounts.type_id
        JOIN hacc.journals ON journals.id = accounts.journal_id
    """


def _balance_sheet_ctes(idx: int, param: str) -> str:
    """Generate the three CTEs for one period of a multi-period balance sheet.

    Returns CTEs named balances_{idx}, balsheet_{idx}, bs_{idx} that compute
    the balance sheet as-of the parameter named `param`.
    """
    return f"""
        balances_{idx} AS (
            SELECT
                accounts.id,
                accounts.type_id,
                accounts.retearn_id,
                SUM(splits.sum) AS debit
            FROM hacc.accounts
            JOIN hacc.splits ON splits.account_id = accounts.id
            JOIN hacc.transactions ON transactions.tid = splits.stid
            WHERE transactions.trandate <= %({param})s
            GROUP BY accounts.id, accounts.type_id, accounts.retearn_id
        ), balsheet_{idx} AS (
            SELECT
                CASE WHEN accounttypes.balance_sheet
                    THEN balances_{idx}.id
                    ELSE ret.id
                END AS account_id,
                balances_{idx}.debit
            FROM balances_{idx}
            JOIN hacc.accounttypes ON accounttypes.id = balances_{idx}.type_id
            LEFT OUTER JOIN hacc.accounts ret ON ret.id = balances_{idx}.retearn_id
        ), bs_{idx} AS (
            SELECT balsheet_{idx}.account_id, SUM(balsheet_{idx}.debit) AS debit
            FROM balsheet_{idx}
            GROUP BY balsheet_{idx}.account_id
            HAVING SUM(balsheet_{idx}.debit) <> 0.
        )"""


def sql_multi_period_balance_sheet(n: int) -> str:
    """Build a single query that computes balance sheets for n periods.

    Parameters are named d_0, d_1, ..., d_{n-1}.
    Returns one row per account that appears in any period, with columns
    bal_0, bal_1, ..., bal_{n-1} for each period's balance.
    """
    # Build the CTE chain
    cte_parts = []
    for i in range(n):
        cte_parts.append(_balance_sheet_ctes(i, f"d_{i}"))

    # Union all account IDs across periods
    union_parts = [f"SELECT account_id FROM bs_{i}" for i in range(n)]
    all_accounts = "all_accounts AS (\n" + "\n            UNION\n".join(
        f"            {p}" for p in union_parts
    ) + "\n        )"
    cte_parts.append(all_accounts)

    # Build the SELECT with one COALESCE column per period
    bal_cols = ",\n            ".join(
        f"COALESCE(bs_{i}.debit, 0) AS bal_{i}" for i in range(n)
    )

    # Build the LEFT JOINs
    joins = "\n        ".join(
        f"LEFT JOIN bs_{i} ON bs_{i}.account_id = aa.account_id"
        for i in range(n)
    )

    return f"""
        WITH {", ".join(cte_parts)}
        SELECT
            accounttypes.id AS atype_id,
            accounttypes.atype_name,
            accounttypes.sort AS atype_sort,
            accounttypes.debit AS debit_account,
            journals.id AS jrn_id,
            journals.jrn_name,
            accounts.id,
            accounts.acc_name,
            accounts.description,
            {bal_cols}
        FROM all_accounts aa
        JOIN hacc.accounts ON accounts.id = aa.account_id
        JOIN hacc.accounttypes ON accounttypes.id = accounts.type_id
        JOIN hacc.journals ON journals.id = accounts.journal_id
        {joins}
        ORDER BY accounttypes.sort, journals.jrn_name, accounts.acc_name
    """


def sql_current_balance_accounts() -> str:
    """Balance sheet accounts with non-zero balances or recent activity."""
    return """
        WITH balance AS (
            """ + sql_balance_sheet_at_date() + """
        ), recent AS (
            SELECT DISTINCT accounts.id
            FROM hacc.accounts
            JOIN hacc.splits ON splits.account_id = accounts.id
            JOIN hacc.transactions ON transactions.tid = splits.stid
            WHERE transactions.trandate
                BETWEEN %(d)s - INTERVAL '30 days'
                AND %(d)s + INTERVAL '30 days'
        )
        SELECT
            accounttypes.id AS atype_id,
            accounttypes.atype_name,
            accounttypes.sort AS atype_sort,
            accounttypes.debit AS debit_account,
            journals.id AS jrn_id,
            journals.jrn_name,
            accounts.id,
            accounts.acc_name,
            accounts.description,
            balance.debit
        FROM hacc.accounts
        LEFT OUTER JOIN hacc.journals ON journals.id = accounts.journal_id
        LEFT OUTER JOIN hacc.accounttypes ON accounttypes.id = accounts.type_id
        LEFT OUTER JOIN balance ON balance.id = accounts.id
        WHERE accounts.id IN (
            (SELECT id FROM balance)
            UNION
            (SELECT id FROM recent)
        )
        AND accounttypes.balance_sheet
        ORDER BY accounttypes.sort, journals.jrn_name, accounts.acc_name
    """


def sql_profit_loss_transactions() -> str:
    """Individual splits for non-balance-sheet accounts within a date range."""
    return """
        SELECT
            accounttypes.id AS atype_id,
            accounttypes.atype_name,
            accounttypes.sort AS atype_sort,
            accounttypes.debit AS debit_account,
            accounts.id AS account_id,
            accounts.acc_name,
            journals.id AS jrn_id,
            journals.jrn_name,
            transactions.tid AS id,
            transactions.tranref AS reference,
            transactions.trandate,
            transactions.payee,
            transactions.memo,
            splits.sum
        FROM hacc.transactions
        JOIN hacc.splits ON transactions.tid = splits.stid
        JOIN hacc.accounts ON splits.account_id = accounts.id
        JOIN hacc.accounttypes ON accounttypes.id = accounts.type_id
        JOIN hacc.journals ON journals.id = accounts.journal_id
        WHERE transactions.trandate BETWEEN %(d1)s AND %(d2)s
            AND NOT accounttypes.balance_sheet
        ORDER BY accounttypes.sort, transactions.trandate, transactions.payee, transactions.memo, transactions.tid
    """


def sql_profit_and_loss() -> str:
    """Profit & loss for a date range (non-balance-sheet accounts)."""
    return """
        WITH deltas AS (
            SELECT
                accounts.id AS account_id,
                SUM(splits.sum) AS debit
            FROM hacc.transactions
            JOIN hacc.splits ON transactions.tid = splits.stid
            JOIN hacc.accounts ON splits.account_id = accounts.id
            JOIN hacc.accounttypes ON accounttypes.id = accounts.type_id
            WHERE transactions.trandate BETWEEN %(d1)s AND %(d2)s
                AND NOT accounttypes.balance_sheet
            GROUP BY accounts.id, accounts.type_id
            HAVING SUM(splits.sum) <> 0
        )
        SELECT
            accounttypes.id AS atype_id,
            accounttypes.atype_name,
            accounttypes.sort AS atype_sort,
            accounttypes.debit AS debit_account,
            journals.id AS jrn_id,
            journals.jrn_name,
            accounts.id,
            accounts.acc_name,
            accounts.description,
            deltas.debit
        FROM deltas
        JOIN hacc.accounts ON accounts.id = deltas.account_id
        JOIN hacc.accounttypes ON accounttypes.id = accounts.type_id
        JOIN hacc.journals ON journals.id = accounts.journal_id
        ORDER BY accounttypes.sort, journals.jrn_name, accounts.acc_name
    """


CURRENT_BALANCE_COLUMNS = [
    ColumnMeta(key="atype_id", label="Type ID", type="uuid"),
    ColumnMeta(key="atype_name", label="Account Type", type="string"),
    ColumnMeta(key="atype_sort", label="Type Sort", type="number"),
    ColumnMeta(key="debit_account", label="Debit Account", type="boolean"),
    ColumnMeta(key="journal", label="Journal", type="ref"),
    ColumnMeta(key="id", label="ID", type="uuid"),
    ColumnMeta(key="acc_name", label="Account", type="string"),
    ColumnMeta(key="description", label="Description", type="string"),
    ColumnMeta(key="balance", label="Balance", type="currency"),
]


def transform_balance_row(row: dict) -> dict:
    """Transform a balance sheet row, sign-adjusting for credit accounts."""
    raw_debit = row["debit"] or 0.0
    balance = raw_debit if row["debit_account"] else -raw_debit
    return {
        "atype_id": row["atype_id"],
        "atype_name": row["atype_name"],
        "atype_sort": row["atype_sort"],
        "debit_account": row["debit_account"],
        "journal": {"id": str(row["jrn_id"]), "name": row["jrn_name"]},
        "id": row["id"],
        "acc_name": row["acc_name"],
        "description": row["description"],
        "balance": balance,
    }


PROFIT_LOSS_COLUMNS = [
    ColumnMeta(key="atype_id", label="Type ID", type="uuid"),
    ColumnMeta(key="atype_name", label="Account Type", type="string"),
    ColumnMeta(key="atype_sort", label="Type Sort", type="number"),
    ColumnMeta(key="debit_account", label="Debit Account", type="boolean"),
    ColumnMeta(key="journal", label="Journal", type="ref"),
    ColumnMeta(key="id", label="ID", type="uuid"),
    ColumnMeta(key="acc_name", label="Account", type="string"),
    ColumnMeta(key="description", label="Description", type="string"),
    ColumnMeta(key="amount", label="Amount", type="currency"),
]


def transform_pnl_row(row: dict) -> dict:
    """Transform a P&L row, sign-adjusting for credit accounts."""
    raw_debit = row["debit"] or 0.0
    amount = raw_debit if row["debit_account"] else -raw_debit
    return {
        "atype_id": row["atype_id"],
        "atype_name": row["atype_name"],
        "atype_sort": row["atype_sort"],
        "debit_account": row["debit_account"],
        "journal": {"id": str(row["jrn_id"]), "name": row["jrn_name"]},
        "id": row["id"],
        "acc_name": row["acc_name"],
        "description": row["description"],
        "amount": amount,
    }


PL_TRANSACTION_COLUMNS = [
    ColumnMeta(key="atype_id", label="Type ID", type="uuid"),
    ColumnMeta(key="atype_name", label="Account Type", type="string"),
    ColumnMeta(key="atype_sort", label="Type Sort", type="number"),
    ColumnMeta(key="debit_account", label="Debit Account", type="boolean"),
    ColumnMeta(key="account_id", label="Account ID", type="uuid"),
    ColumnMeta(key="acc_name", label="Account", type="string"),
    ColumnMeta(key="journal", label="Journal", type="ref"),
    ColumnMeta(key="id", label="ID", type="uuid"),
    ColumnMeta(key="reference", label="Reference", type="string"),
    ColumnMeta(key="trandate", label="Date", type="date"),
    ColumnMeta(key="payee", label="Payee", type="string"),
    ColumnMeta(key="memo", label="Memo", type="string"),
    ColumnMeta(key="amount", label="Amount", type="currency"),
]


def transform_pl_txn_row(row: dict) -> dict:
    """Transform a P&L transaction row, sign-adjusting for credit accounts."""
    raw = float(row["sum"] or 0.0)
    amount = raw if row["debit_account"] else -raw
    return {
        "atype_id": row["atype_id"],
        "atype_name": row["atype_name"],
        "atype_sort": row["atype_sort"],
        "debit_account": row["debit_account"],
        "account_id": row["account_id"],
        "acc_name": row["acc_name"],
        "journal": {"id": str(row["jrn_id"]), "name": row["jrn_name"]},
        "id": row["id"],
        "reference": row["reference"],
        "trandate": row["trandate"].isoformat()
        if hasattr(row["trandate"], "isoformat")
        else row["trandate"],
        "payee": row["payee"],
        "memo": row["memo"],
        "amount": amount,
    }


def sql_payee_summary() -> str:
    """Payee summary for a single account over a date range."""
    return """
        WITH memo_grouped AS (
            SELECT
                transactions.payee,
                transactions.memo,
                SUM(splits.sum) AS debit
            FROM hacc.transactions
            JOIN hacc.splits ON splits.stid = transactions.tid
            JOIN hacc.accounts ON splits.account_id = accounts.id
            WHERE accounts.id = %(account_id)s
              AND transactions.trandate BETWEEN %(date1)s AND %(date2)s
            GROUP BY transactions.payee, transactions.memo
        )
        SELECT
            payee,
            SUM(debit) AS debit,
            array_agg(
                format('%%s (%%s)', memo, to_char(debit, 'FM999,999.90'))
                ORDER BY debit DESC
            ) AS items
        FROM memo_grouped
        GROUP BY payee
        ORDER BY payee
    """


def sql_speculative_rows() -> str:
    """Predicted near-future splits for one account.

    Any payee/memo pair seen at least twice in the last 12 months is treated as
    recurring at its average interval; occurrences that land in the next three
    weeks are returned with the average amount (raw debit sign).
    """
    return """
        WITH
        recent_txns AS (
            SELECT transactions.trandate, transactions.payee, transactions.memo, splits.sum AS amount
            FROM hacc.splits
            JOIN hacc.transactions ON transactions.tid = splits.stid
            WHERE splits.account_id = %(account_id)s
              AND transactions.trandate >= CURRENT_DATE - INTERVAL '12 months'
        ),
        recurrence_groups AS (
            SELECT
                payee, memo,
                MAX(trandate) AS last_date,
                AVG(amount) AS avg_amount,
                (MAX(trandate) - MIN(trandate))::FLOAT / (COUNT(*) - 1) AS avg_days_between
            FROM recent_txns
            GROUP BY payee, memo
            HAVING COUNT(*) >= 2
        ),
        speculative AS (
            SELECT
                (rg.last_date + (rg.avg_days_between * g.n)::INTEGER)::DATE AS trandate,
                rg.payee, rg.memo,
                rg.avg_amount AS amount
            FROM recurrence_groups rg
            CROSS JOIN generate_series(1, 30) AS g(n)
        )
        SELECT trandate, payee, memo, amount
        FROM speculative
        WHERE trandate BETWEEN CURRENT_DATE AND CURRENT_DATE + INTERVAL '3 weeks'
        ORDER BY trandate, payee, memo
    """


def sql_unbalanced_transactions() -> str:
    """Transactions whose splits don't net to zero within some journal.

    Grouped per (transaction, journal): a transaction that balances overall but
    moves money between journals still shows up, once per affected journal.
    """
    return """
        WITH by_journal AS (
            SELECT
                splits.stid,
                accounts.journal_id,
                COALESCE(SUM(splits.sum), 0) AS imbalance
            FROM hacc.splits
            JOIN hacc.accounts ON accounts.id = splits.account_id
            GROUP BY splits.stid, accounts.journal_id
            HAVING COALESCE(SUM(splits.sum), 0) <> 0
        )
        SELECT
            transactions.tid AS id,
            transactions.trandate,
            transactions.tranref AS reference,
            transactions.payee,
            transactions.memo,
            journals.id AS jrn_id,
            journals.jrn_name,
            by_journal.imbalance,
            (
                SELECT COALESCE(SUM(all_splits.sum), 0)
                FROM hacc.splits all_splits
                WHERE all_splits.stid = transactions.tid
            ) AS txn_imbalance
        FROM by_journal
        JOIN hacc.transactions ON transactions.tid = by_journal.stid
        JOIN hacc.journals ON journals.id = by_journal.journal_id
        ORDER BY journals.jrn_name, transactions.trandate DESC NULLS FIRST, transactions.tid
    """


UNBALANCED_TRANSACTION_COLUMNS = [
    ColumnMeta(key="id", label="Transaction ID", type="uuid"),
    ColumnMeta(key="trandate", label="Date", type="date"),
    ColumnMeta(key="reference", label="Reference", type="string"),
    ColumnMeta(key="payee", label="Payee", type="string"),
    ColumnMeta(key="memo", label="Memo", type="string"),
    ColumnMeta(key="journal", label="Journal", type="ref"),
    ColumnMeta(key="imbalance", label="Journal Imbalance", type="currency"),
    ColumnMeta(key="txn_imbalance", label="Transaction Imbalance", type="currency"),
]


def transform_unbalanced_row(row: dict) -> dict:
    """Transform an unbalanced transaction row (amounts are net debits)."""
    return {
        "id": str(row["id"]),
        "trandate": row["trandate"].isoformat() if row["trandate"] else None,
        "reference": row["reference"],
        "payee": row["payee"],
        "memo": row["memo"],
        "journal": {"id": str(row["jrn_id"]), "name": row["jrn_name"]},
        "imbalance": round(row["imbalance"], 2),
        "txn_imbalance": round(row["txn_imbalance"], 2),
    }


# ---------------------------------------------------------------------------
# Account activity
# ---------------------------------------------------------------------------


def sql_account_activity() -> str:
    """Every split posted to one account within [d1, d2], one row per split."""
    return """
        SELECT
            transactions.tid,
            transactions.trandate,
            transactions.tranref AS reference,
            transactions.payee,
            transactions.memo,
            splits.sum AS amount,
            EXISTS (
                SELECT 1
                FROM hacc.tagsplits
                JOIN hacc.tags ON tags.id = tagsplits.tag_id
                WHERE tagsplits.split_id = splits.sid
                  AND tags.tag_name = 'Bank Reconciled'
            ) AS is_reconciled
        FROM hacc.splits
        JOIN hacc.transactions ON transactions.tid = splits.stid
        WHERE splits.account_id = %(account_id)s
          AND transactions.trandate >= %(d1)s
          AND (%(d2)s::DATE IS NULL OR transactions.trandate <= %(d2)s)
        ORDER BY transactions.trandate, transactions.tranref, transactions.payee, splits.sum, transactions.tid
    """


def sql_account_balance_before() -> str:
    """Net debit balance of one account from all splits dated before d."""
    return """
        SELECT COALESCE(SUM(splits.sum), 0) AS debit
        FROM hacc.splits
        JOIN hacc.transactions ON transactions.tid = splits.stid
        WHERE splits.account_id = %(account_id)s
          AND transactions.trandate < %(d)s
    """


@dataclasses.dataclass
class AccountMeta:
    acc_name: str
    balance_sheet: bool
    debit_account: bool

    @property
    def sign(self) -> int:
        """Multiplier turning a raw (debit-positive) amount into the account's natural sign."""
        return 1 if self.debit_account else -1


async def fetch_account_meta(conn: psycopg.AsyncConnection, account_id: str) -> AccountMeta:
    """Name and account-type flags for one account; 404 if it doesn't exist."""
    async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        await cur.execute(
            "SELECT accounts.acc_name, accounttypes.balance_sheet, accounttypes.debit AS debit_account "
            "FROM hacc.accounts "
            "JOIN hacc.accounttypes ON accounttypes.id = accounts.type_id "
            "WHERE accounts.id = %(account_id)s",
            {"account_id": account_id},
        )
        row = await cur.fetchone()
    if row is None:
        raise NotFoundException(detail="Account not found")
    return AccountMeta(
        acc_name=row["acc_name"],
        balance_sheet=bool(row["balance_sheet"]),
        debit_account=bool(row["debit_account"]),
    )


@dataclasses.dataclass
class AccountActivityRow:
    # None for speculative rows, which have no recorded transaction.
    tid: str | None
    trandate: str
    reference: str | None
    payee: str | None
    memo: str | None
    amount: float
    # Running balance after this row; None for non-balance-sheet accounts.
    balance: float | None
    # Split carries the 'Bank Reconciled' tag.
    is_reconciled: bool = False
    # A predicted recurring transaction (running balance report only).
    is_speculative: bool = False


@dataclasses.dataclass
class AccountActivityResponse:
    account_id: str
    account_name: str
    balance_sheet: bool
    debit_account: bool
    d1: str
    # None when the report runs to the end of the recorded data.
    d2: str | None
    # Sum of the rows (sign-adjusted so the account's natural side is positive).
    total: float
    # Balance at the close of initial_date (the day before d1) and after the
    # last row; None for non-balance-sheet accounts.
    initial_date: str | None
    initial_balance: float | None
    final_balance: float | None
    data: list[AccountActivityRow]


async def fetch_account_activity(
    conn: psycopg.AsyncConnection,
    account_id: str,
    d1: datetime.date,
    d2: datetime.date | None,
) -> AccountActivityResponse:
    """Load the activity of one account, with a running balance for balance sheet accounts.

    Covers [d1, d2], or everything from d1 on when d2 is None. Amounts are
    sign-adjusted so the account's natural side is positive (debits for
    assets/expenses, credits for liabilities/equity/income).
    """
    meta = await fetch_account_meta(conn, account_id)

    async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        await cur.execute(sql_account_activity(), {"account_id": account_id, "d1": d1, "d2": d2})
        rows = await cur.fetchall()

    initial: float | None = None
    if meta.balance_sheet:
        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(sql_account_balance_before(), {"account_id": account_id, "d": d1})
            bal_row = await cur.fetchone()
        initial = _natural(bal_row["debit"] if bal_row else 0, meta.sign)

    data = [
        AccountActivityRow(
            tid=str(row["tid"]),
            trandate=row["trandate"].isoformat(),
            reference=row["reference"],
            payee=row["payee"],
            memo=row["memo"],
            amount=_natural(row["amount"], meta.sign),
            balance=None,
            is_reconciled=bool(row["is_reconciled"]),
        )
        for row in rows
    ]

    report = AccountActivityResponse(
        account_id=account_id,
        account_name=meta.acc_name,
        balance_sheet=meta.balance_sheet,
        debit_account=meta.debit_account,
        d1=d1.isoformat(),
        d2=d2.isoformat() if d2 else None,
        total=0.0,
        initial_date=(d1 - datetime.timedelta(days=1)).isoformat() if meta.balance_sheet else None,
        initial_balance=initial,
        final_balance=None,
        data=data,
    )
    _apply_running_balance(report)
    return report


def _natural(raw: Any, sign: int) -> float:
    """Raw debit-positive amount -> account's natural sign, rounded to cents.

    "+ 0.0" folds -0.0 (a zero on a credit account) to 0.0.
    """
    return round(float(raw or 0) * sign, 2) + 0.0


def _apply_running_balance(report: AccountActivityResponse) -> None:
    """(Re)compute total, per-row running balance and final balance from report.data."""
    running = report.initial_balance
    total = 0.0
    for row in report.data:
        total = round(total + row.amount, 2)
        if running is not None:
            running = round(running + row.amount, 2)
        row.balance = running
    report.total = total
    report.final_balance = running


async def fetch_account_running_balance(
    conn: psycopg.AsyncConnection,
    account_id: str,
    d: datetime.date,
) -> AccountActivityResponse:
    """Account activity from d onward, plus speculative near-future rows merged in by date."""
    report = await fetch_account_activity(conn, account_id, d, None)
    if not report.balance_sheet:
        raise HTTPException(status_code=400, detail="Account is not a balance sheet account")
    sign = 1 if report.debit_account else -1

    async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        await cur.execute(sql_speculative_rows(), {"account_id": account_id})
        rows = await cur.fetchall()
    speculative = [
        AccountActivityRow(
            tid=None,
            trandate=row["trandate"].isoformat(),
            reference=None,
            payee=row["payee"],
            memo=row["memo"],
            amount=_natural(row["amount"], sign),
            balance=None,
            is_speculative=True,
        )
        for row in rows
    ]
    # Stable sort: recorded rows keep their order and precede predictions on the same day.
    report.data = sorted(report.data + speculative, key=lambda r: (r.trandate, r.is_speculative))
    _apply_running_balance(report)
    return report


def build_account_activity_xlsx(report: AccountActivityResponse) -> bytes:
    """Account activity workbook: the ledger rows, bracketed by initial and
    final balance lines for balance sheet accounts, or followed by a total
    line otherwise.
    """
    val_headers = ["Amount", "Balance"] if report.balance_sheet else ["Amount"]
    text_headers = ["Date", "Ref", "Payee", "Memo"] + (["Rec"] if report.balance_sheet else [])
    rs = ReportSheet("Account Activity", n_text=len(text_headers), n_val=len(val_headers))
    rs.write_title(f"Account Activity — {report.account_name}")
    rs.write_note(f"{report.d1} through {report.d2 or 'end of data'}")
    rs.write_generated()
    rs.write_blank()
    rs.write_headers(text_headers, val_headers)
    widths: list[float] = [12, 12, 32, 36, 14, 14]
    if report.balance_sheet:
        widths.insert(4, 6)  # Rec column sits between Memo and the amounts
    rs.set_col_widths(widths)

    if report.balance_sheet:
        rs.write_value_row(
            f"Initial Balance ({report.initial_date})", [None, report.initial_balance], fill=FILL_SUBTOTAL,
        )

    first_data_row = rs.row
    for row in report.data:
        values: list[float | None] = [row.amount]
        if report.balance_sheet:
            values.append(row.balance)
        texts: list[str | datetime.date] = [
            datetime.date.fromisoformat(row.trandate), row.reference or "", row.payee or "", row.memo or "",
        ]
        if report.balance_sheet:
            texts.append("R" if row.is_reconciled else "")
        rs.write_data_row(texts, values)

    if report.balance_sheet:
        rs.write_value_row(
            f"Final Balance ({report.d2})" if report.d2 else "Final Balance",
            [None, report.final_balance],
            fill=FILL_ASSETS,
        )
    elif report.data:
        rs.write_formula_row("Total", {0: f"=SUM({rs.val_range(first_data_row, rs.row - 1)})"}, fill=FILL_ASSETS)
    else:
        rs.write_value_row("Total", [0.0], fill=FILL_ASSETS)

    return rs.to_bytes()


def _parse_date(value: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid date: {value}") from exc


def _slugify(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return slug or "account"


class FinancialsController(Controller):
    path = "/api/reports"
    tags = ["reports"]

    @get(
        "/current-balance-accounts",
        guards=[require_capability("transactions:read")],
    )
    async def current_balance_accounts(
        self,
        conn: psycopg.AsyncConnection,
        d: str = Parameter(
            default=None,
            description="Report date (ISO 8601). Defaults to today.",
        ),
    ) -> MultiRowResponse:
        """Balance sheet accounts with non-zero balances or recent activity."""
        if d is None:
            d = datetime.date.today().isoformat()
        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(sql_current_balance_accounts(), {"d": d})
            rows = await cur.fetchall()
            data = [transform_balance_row(dict(row)) for row in rows]
            return MultiRowResponse(
                columns=CURRENT_BALANCE_COLUMNS, data=data
            )

    @get(
        "/multi-period-balance-sheet",
        guards=[require_capability("transactions:read")],
    )
    async def multi_period_balance_sheet(
        self,
        conn: psycopg.AsyncConnection,
        year: int = Parameter(description="Report year."),
        month: int = Parameter(description="Report month (1-12)."),
        periods: int = Parameter(description="Number of annual periods."),
    ) -> dict[str, Any]:
        """Balance sheet across multiple same-month annual periods."""
        # Compute the last day of the target month for each year
        dates: list[str] = []
        for i in range(periods):
            y = year - i
            last_day = calendar.monthrange(y, month)[1]
            dates.append(datetime.date(y, month, last_day).isoformat())

        n = len(dates)
        params = {f"d_{i}": dates[i] for i in range(n)}

        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(sql_multi_period_balance_sheet(n), params)
            rows = await cur.fetchall()

        data = []
        for row in rows:
            is_debit = row["debit_account"]
            balances = []
            for i in range(n):
                raw = row[f"bal_{i}"] or 0.0
                balances.append(raw if is_debit else -raw)
            data.append({
                "atype_id": row["atype_id"],
                "atype_name": row["atype_name"],
                "atype_sort": row["atype_sort"],
                "debit_account": is_debit,
                "journal": {"id": str(row["jrn_id"]), "name": row["jrn_name"]},
                "id": row["id"],
                "acc_name": row["acc_name"],
                "description": row["description"],
                "balances": balances,
            })

        return {"periods": dates, "data": data}

    @get(
        "/profit-loss",
        guards=[require_capability("transactions:read")],
    )
    async def profit_and_loss(
        self,
        conn: psycopg.AsyncConnection,
        d1: str = Parameter(
            default=None,
            description="Start date (ISO 8601). Defaults to start of current year.",
        ),
        d2: str = Parameter(
            default=None,
            description="End date (ISO 8601). Defaults to today.",
        ),
    ) -> MultiRowResponse:
        """Profit & loss statement for a date range."""
        today = datetime.date.today()
        if d1 is None:
            d1 = today.replace(month=1, day=1).isoformat()
        if d2 is None:
            d2 = today.isoformat()
        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(sql_profit_and_loss(), {"d1": d1, "d2": d2})
            rows = await cur.fetchall()
            data = [transform_pnl_row(dict(row)) for row in rows]
            return MultiRowResponse(
                columns=PROFIT_LOSS_COLUMNS, data=data
            )

    @get(
        "/profit-loss-transactions",
        guards=[require_capability("transactions:read")],
    )
    async def profit_loss_transactions(
        self,
        conn: psycopg.AsyncConnection,
        d1: str = Parameter(
            default=None,
            description="Start date (ISO 8601). Defaults to start of current year.",
        ),
        d2: str = Parameter(
            default=None,
            description="End date (ISO 8601). Defaults to today.",
        ),
    ) -> MultiRowResponse:
        """P&L transaction detail for a date range."""
        today = datetime.date.today()
        if d1 is None:
            d1 = today.replace(month=1, day=1).isoformat()
        if d2 is None:
            d2 = today.isoformat()
        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(
                sql_profit_loss_transactions(), {"d1": d1, "d2": d2}
            )
            rows = await cur.fetchall()
            data = [transform_pl_txn_row(dict(row)) for row in rows]
            return MultiRowResponse(
                columns=PL_TRANSACTION_COLUMNS, data=data
            )

    @get("/payee-summary", guards=[require_capability("transactions:read")])
    async def payee_summary(
        self,
        conn: psycopg.AsyncConnection,
        account_id: str = Parameter(description="Account UUID"),
        date1: str = Parameter(description="Start date (ISO 8601)"),
        date2: str = Parameter(description="End date (ISO 8601)"),
    ) -> dict[str, Any]:
        """Payee summary for a single account over a date range."""
        meta = await fetch_account_meta(conn, account_id)

        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(
                sql_payee_summary(),
                {"account_id": account_id, "date1": date1, "date2": date2},
            )
            rows = await cur.fetchall()

        data = [
            {
                "payee": row["payee"],
                "debit": float(row["debit"] or 0.0),
                "items": row["items"] or [],
            }
            for row in rows
        ]

        return {
            "account_name": meta.acc_name,
            "date1": date1,
            "date2": date2,
            "debit_account": meta.debit_account,
            "data": data,
        }

    @get("/transaction-detail", guards=[require_capability("transactions:read")])
    async def transaction_detail(
        self,
        conn: psycopg.AsyncConnection,
        d1: str = Parameter(description="Start date (ISO 8601)"),
        d2: str = Parameter(description="End date (ISO 8601)"),
    ) -> dict[str, Any]:
        """All splits in a date range with sibling accounts, sorted by date/payee/memo/sum."""
        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(
                """
                SELECT
                    t.trandate,
                    t.tranref AS reference,
                    a.acc_name,
                    t.payee,
                    t.memo,
                    s.sum,
                    (
                        SELECT string_agg(a2.acc_name, '; ' ORDER BY at2.sort, a2.acc_name)
                        FROM hacc.splits s2
                        JOIN hacc.accounts a2 ON a2.id = s2.account_id
                        JOIN hacc.accounttypes at2 ON at2.id = a2.type_id
                        WHERE s2.stid = t.tid
                    ) AS accounts
                FROM hacc.transactions t
                JOIN hacc.splits s ON s.stid = t.tid
                JOIN hacc.accounts a ON a.id = s.account_id
                WHERE t.trandate BETWEEN %(d1)s AND %(d2)s
                ORDER BY t.trandate, t.payee, t.memo, s.sum
                """,
                {"d1": d1, "d2": d2},
            )
            rows = await cur.fetchall()
        data = [
            {
                "trandate": row["trandate"].isoformat() if hasattr(row["trandate"], "isoformat") else row["trandate"],
                "reference": row["reference"],
                "acc_name": row["acc_name"],
                "payee": row["payee"],
                "memo": row["memo"],
                "sum": float(row["sum"] or 0.0),
                "accounts": row["accounts"],
            }
            for row in rows
        ]
        return {"d1": d1, "d2": d2, "data": data}

    @get("/account-running-balance", guards=[require_capability("transactions:read")])
    async def account_running_balance(
        self,
        conn: psycopg.AsyncConnection,
        account_id: str = Parameter(description="Account UUID"),
        d: str = Parameter(
            default=None,
            description="Start date (ISO 8601). Defaults to start of current year.",
        ),
    ) -> AccountActivityResponse:
        """Ledger-style running balance for a single balance sheet account, from d onward,
        with speculative near-future recurring transactions."""
        start = _parse_date(d) if d else datetime.date.today().replace(month=1, day=1)
        return await fetch_account_running_balance(conn, account_id, start)

    @get("/account-activity", guards=[require_capability("transactions:read")])
    async def account_activity(
        self,
        conn: psycopg.AsyncConnection,
        account_id: str = Parameter(description="Account UUID"),
        d1: str = Parameter(description="Start date, inclusive (ISO 8601)"),
        d2: str = Parameter(description="End date, inclusive (ISO 8601)"),
    ) -> AccountActivityResponse:
        """Activity of one account over a date range; running balance for balance sheet accounts."""
        return await fetch_account_activity(conn, account_id, _parse_date(d1), _parse_date(d2))

    @get("/account-activity/export", guards=[require_capability("transactions:read")])
    async def account_activity_export(
        self,
        conn: psycopg.AsyncConnection,
        account_id: str = Parameter(description="Account UUID"),
        d1: str = Parameter(description="Start date, inclusive (ISO 8601)"),
        d2: str = Parameter(description="End date, inclusive (ISO 8601)"),
    ) -> Response:
        """Download the account activity report as a formatted xlsx."""
        report = await fetch_account_activity(conn, account_id, _parse_date(d1), _parse_date(d2))
        content = build_account_activity_xlsx(report)
        filename = f"activity-{_slugify(report.account_name)}-{report.d1}-{report.d2 or 'end'}.xlsx"
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @get(
        "/unbalanced-transactions",
        guards=[require_capability("transactions:read")],
    )
    async def unbalanced_transactions(
        self,
        conn: psycopg.AsyncConnection,
    ) -> MultiRowResponse:
        """Transactions that don't balance within each journal they touch (should be empty)."""
        async with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            await cur.execute(sql_unbalanced_transactions())
            rows = await cur.fetchall()
        data = [transform_unbalanced_row(dict(row)) for row in rows]
        return MultiRowResponse(columns=UNBALANCED_TRANSACTION_COLUMNS, data=data)
