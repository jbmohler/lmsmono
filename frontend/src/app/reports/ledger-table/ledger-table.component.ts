import { Component, ChangeDetectionStrategy, input, output } from '@angular/core';
import { CurrencyPipe, DatePipe } from '@angular/common';
import { AccountActivityResponse, AccountActivityRow } from '../report.models';

/**
 * Ledger table for one account's activity, shared by the Account Activity and
 * Account Running Balance reports. Balance sheet accounts get a running balance
 * column bracketed by Initial/Final Balance lines; other accounts get a Total.
 * Speculative (predicted) rows are shown italic on an amber background.
 */
@Component({
  selector: 'app-ledger-table',
  templateUrl: './ledger-table.component.html',
  styleUrl: './ledger-table.component.scss',
  imports: [CurrencyPipe, DatePipe],
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class LedgerTableComponent {
  report = input.required<AccountActivityResponse>();

  /** A recorded row was activated (click or Enter). */
  openTransaction = output<string>();
  /** A speculative row was activated (click or Enter). */
  openSpeculative = output<AccountActivityRow>();

  activate(row: AccountActivityRow): void {
    if (row.tid) {
      this.openTransaction.emit(row.tid);
    } else {
      this.openSpeculative.emit(row);
    }
  }
}
