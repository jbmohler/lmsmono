import { LocalDate } from '@js-joda/core';
import { Component, computed, effect, inject, signal, ChangeDetectionStrategy } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { KeyValuePipe } from '@angular/common';
import { Subject, switchMap, filter } from 'rxjs';
import { AccountService } from '@finances/services/account.service';
import { PageTitleService } from '@core/page-title.service';
import { ReportService } from '../report.service';
import { formatReportDate } from '../report-date';
import { LedgerTableComponent } from '../ledger-table/ledger-table.component';
import { TransactionEntryComponent } from '../../finances/transactions/transaction-entry/transaction-entry.component';

interface GenerateParams {
  accountId: string;
  d1: string;
  d2: string;
}

@Component({
  selector: 'app-account-activity',
  templateUrl: './account-activity.component.html',
  styleUrl: './account-activity.component.scss',
  imports: [RouterLink, KeyValuePipe, LedgerTableComponent, TransactionEntryComponent],
  changeDetection: ChangeDetectionStrategy.Eager,
  host: {
    '(window:keydown)': 'handleKeydown($event)',
  },
})
export class AccountActivityComponent {
  private reportService = inject(ReportService);
  private accountService = inject(AccountService);
  private pageTitle = inject(PageTitleService);

  filtersOpen = signal(false);
  editTransactionId = signal<string | undefined>(undefined);

  selectedAccountId = signal('');
  d1 = signal(LocalDate.now().withDayOfYear(1).toString());
  d2 = signal(LocalDate.now().toString());

  accountsByType = this.accountService.accountsByType;

  private generate$ = new Subject<GenerateParams>();

  report = toSignal(
    this.generate$.pipe(
      filter((p) => p.accountId.length > 0 && p.d1.length === 10 && p.d2.length === 10),
      switchMap((p) => this.reportService.accountActivity(p.accountId, p.d1, p.d2)),
    ),
  );

  /** Date range of the generated report (not the pending inputs), for the heading. */
  periodLabel = computed(() => {
    const r = this.report();
    return r?.d2 ? `${formatReportDate(r.d1)} – ${formatReportDate(r.d2)}` : '';
  });

  /** Export the report as displayed, not the pending filter selection. */
  exportUrl = computed(() => {
    const r = this.report();
    return r?.d2 ? this.reportService.accountActivityExportUrl(r.account_id, r.d1, r.d2) : null;
  });

  constructor() {
    effect(() => {
      this.pageTitle.setDetail(this.report()?.account_name || null);
    });
  }

  onAccountChange(event: Event): void {
    this.selectedAccountId.set((event.target as HTMLSelectElement).value);
  }

  onD1Change(event: Event): void {
    this.d1.set((event.target as HTMLInputElement).value);
  }

  onD2Change(event: Event): void {
    this.d2.set((event.target as HTMLInputElement).value);
  }

  generate(): void {
    const accountId = this.selectedAccountId();
    if (!accountId) return;
    this.generate$.next({ accountId, d1: this.d1(), d2: this.d2() });
  }

  openTransaction(id: string): void {
    this.editTransactionId.set(id);
  }

  closeEntryDialog(): void {
    this.editTransactionId.set(undefined);
  }

  onDialogSave(): void {
    this.closeEntryDialog();
    this.generate();
  }

  handleKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      this.generate();
    }
  }
}
