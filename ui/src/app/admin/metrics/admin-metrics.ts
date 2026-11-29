import { Component, inject, OnInit, signal, ChangeDetectionStrategy } from '@angular/core';
import { AdminApi } from '../admin-api';
import { AdminMeasure } from '../../models';

// The measure keys Mastodon's admin dashboard requests.
const MEASURE_KEYS = [
  'active_users',
  'new_users',
  'interactions',
  'opened_reports',
  'resolved_reports',
];

@Component({
  selector: 'app-admin-metrics',
  imports: [],
  templateUrl: './admin-metrics.html',
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: './admin-lists.css',
})
export class AdminMetrics implements OnInit {
  private api = inject(AdminApi);

  protected measures = signal<AdminMeasure[]>([]);
  protected loading = signal(true);

  ngOnInit(): void {
    const end = new Date();
    const start = new Date(end.getTime() - 30 * 24 * 3600 * 1000);
    this.api.measures(MEASURE_KEYS, start.toISOString(), end.toISOString()).subscribe({
      next: (m) => {
        this.measures.set(m);
        this.loading.set(false);
      },
      error: () => this.loading.set(false),
    });
  }
}
