import { ItemRef } from '@core/api/api.types';

export interface BalanceSheetRow {
  atype_id: string;
  atype_name: string;
  atype_sort: number;
  debit_account: boolean;
  journal: ItemRef;
  id: string;
  acc_name: string;
  description: string;
  balance: number | null;
}

export interface AccountTypeGroup<T extends BalanceSheetRow | ProfitLossRow = BalanceSheetRow> {
  atype_id: string;
  atype_name: string;
  debit_account: boolean;
  accounts: T[];
  subtotal: number;
}

export interface ProfitLossRow {
  atype_id: string;
  atype_name: string;
  atype_sort: number;
  debit_account: boolean;
  journal: ItemRef;
  id: string;
  acc_name: string;
  description: string;
  amount: number | null;
}

export interface ProfitLossTransactionRow {
  atype_id: string;
  atype_name: string;
  atype_sort: number;
  debit_account: boolean;
  account_id: string;
  acc_name: string;
  journal: ItemRef;
  id: string;
  trandate: string;
  payee: string | null;
  memo: string | null;
  amount: number | null;
}

export interface ProfitLossTransactionGroup {
  atype_id: string;
  atype_name: string;
  debit_account: boolean;
  rows: ProfitLossTransactionRow[];
  subtotal: number;
}

export interface MultiPeriodBalanceSheetRow {
  atype_id: string;
  atype_name: string;
  atype_sort: number;
  debit_account: boolean;
  journal: ItemRef;
  id: string;
  acc_name: string;
  description: string;
  balances: number[];
}

export interface MultiPeriodBalanceSheetResponse {
  periods: string[];
  data: MultiPeriodBalanceSheetRow[];
}

export interface MultiPeriodAccountTypeGroup {
  atype_id: string;
  atype_name: string;
  debit_account: boolean;
  accounts: MultiPeriodBalanceSheetRow[];
  subtotals: number[];
}

/** One rolling window of a multi-period profit & loss report. */
export interface ProfitLossPeriod {
  /** Ending month, e.g. "Jun 2026". */
  label: string;
  d1: string;
  d2: string;
}

export interface MultiPeriodProfitLossAccount {
  id: string;
  acc_name: string;
  description: string;
  journal: ItemRef;
  /** One amount per period, aligned with the report's period list. */
  amounts: number[];
}

export interface MultiPeriodProfitLossGroup {
  atype_id: string;
  atype_name: string;
  atype_sort: number;
  debit_account: boolean;
  accounts: MultiPeriodProfitLossAccount[];
  subtotals: number[];
}

export interface PayeeSummaryRow {
  payee: string | null;
  debit: number;
  items: string[];
}

export interface PayeeSummaryResponse {
  account_name: string;
  date1: string;
  date2: string;
  debit_account: boolean;
  data: PayeeSummaryRow[];
}

/** One split posted to the report's account. Amounts are sign-adjusted so the
 * account's natural side (debit for assets/expenses, credit otherwise) is positive. */
export interface AccountActivityRow {
  /** Null for speculative rows, which have no recorded transaction. */
  tid: string | null;
  trandate: string;
  reference: string | null;
  payee: string | null;
  memo: string | null;
  amount: number;
  /** Running balance after this row; null for non-balance-sheet accounts. */
  balance: number | null;
  /** Split carries the 'Bank Reconciled' tag. */
  is_reconciled: boolean;
  /** A predicted recurring transaction (running balance report only). */
  is_speculative: boolean;
}

export interface AccountActivityResponse {
  account_id: string;
  account_name: string;
  balance_sheet: boolean;
  debit_account: boolean;
  d1: string;
  /** Null when the report runs to the end of the data (running balance). */
  d2: string | null;
  total: number;
  /** Balance at the close of initial_date (the day before d1) and after the last
   * row; null for non-balance-sheet accounts. */
  initial_date: string | null;
  initial_balance: number | null;
  final_balance: number | null;
  data: AccountActivityRow[];
}

/** A transaction whose splits don't net to zero within one journal. */
export interface UnbalancedTransactionRow {
  id: string;
  trandate: string | null;
  reference: string | null;
  payee: string | null;
  memo: string | null;
  journal: ItemRef;
  /** Net debit of this transaction's splits within this journal. */
  imbalance: number;
  /** Net debit of all this transaction's splits (0 when only journals disagree). */
  txn_imbalance: number;
}
