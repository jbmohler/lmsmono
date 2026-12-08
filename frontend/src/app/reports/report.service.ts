import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable, forkJoin } from 'rxjs';
import { ApiService } from '@core/api/api.service';
import { MultiRowResponse } from '@core/api/api.types';
import {
  AccountActivityResponse,
  BalanceSheetRow,
  MultiPeriodBalanceSheetResponse,
  PayeeSummaryResponse,
  ProfitLossRow,
  ProfitLossTransactionRow,
  UnbalancedTransactionRow,
} from './report.models';

@Injectable({ providedIn: 'root' })
export class ReportService {
  private api = inject(ApiService);
  private http = inject(HttpClient);

  currentBalanceAccounts(d: string): Observable<MultiRowResponse<BalanceSheetRow>> {
    return this.api.getMany<BalanceSheetRow>('/api/reports/current-balance-accounts', { d });
  }

  unbalancedTransactions(): Observable<MultiRowResponse<UnbalancedTransactionRow>> {
    return this.api.getMany<UnbalancedTransactionRow>('/api/reports/unbalanced-transactions');
  }

  profitAndLoss(d1: string, d2: string): Observable<MultiRowResponse<ProfitLossRow>> {
    return this.api.getMany<ProfitLossRow>('/api/reports/profit-loss', { d1, d2 });
  }

  /**
   * Profit & loss for several date windows — one request per period, since the
   * endpoint takes a single range. forkJoin fails the whole report if any
   * period fails: a partial set of columns would be misleading.
   */
  multiPeriodProfitLoss(
    periods: { d1: string; d2: string }[],
  ): Observable<MultiRowResponse<ProfitLossRow>[]> {
    return forkJoin(periods.map(p => this.profitAndLoss(p.d1, p.d2)));
  }

  profitLossTransactions(
    d1: string,
    d2: string,
  ): Observable<MultiRowResponse<ProfitLossTransactionRow>> {
    return this.api.getMany<ProfitLossTransactionRow>('/api/reports/profit-loss-transactions', {
      d1,
      d2,
    });
  }

  /** Account activity from d onward, plus speculative near-future rows. */
  accountRunningBalance(accountId: string, d: string): Observable<AccountActivityResponse> {
    const params = new HttpParams().set('account_id', accountId).set('d', d);
    return this.http.get<AccountActivityResponse>('/api/reports/account-running-balance', { params });
  }

  accountActivity(accountId: string, d1: string, d2: string): Observable<AccountActivityResponse> {
    const params = new HttpParams().set('account_id', accountId).set('d1', d1).set('d2', d2);
    return this.http.get<AccountActivityResponse>('/api/reports/account-activity', { params });
  }

  /** Download URL for the xlsx export of the same report. */
  accountActivityExportUrl(accountId: string, d1: string, d2: string): string {
    const params = new HttpParams().set('account_id', accountId).set('d1', d1).set('d2', d2);
    return `/api/reports/account-activity/export?${params.toString()}`;
  }

  paySummary(accountId: string, date1: string, date2: string): Observable<PayeeSummaryResponse> {
    const params = new HttpParams()
      .set('account_id', accountId)
      .set('date1', date1)
      .set('date2', date2);
    return this.http.get<PayeeSummaryResponse>('/api/reports/payee-summary', { params });
  }

  multiPeriodBalanceSheet(
    year: number,
    month: number,
    periods: number,
  ): Observable<MultiPeriodBalanceSheetResponse> {
    const params = new HttpParams()
      .set('year', year)
      .set('month', month)
      .set('periods', periods);
    return this.http.get<MultiPeriodBalanceSheetResponse>(
      '/api/reports/multi-period-balance-sheet',
      { params },
    );
  }
}
