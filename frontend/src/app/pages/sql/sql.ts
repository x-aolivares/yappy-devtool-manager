import { Component, computed, inject, signal } from '@angular/core';
import {
  EnvironmentInfo,
  MigrationResponse,
  QueryResponse,
  QueryResultResponse,
} from '../../api-gen/models';
import { EnvironmentService } from '../../core/services/environment.service';
import { DbService } from '../../core/services/db.service';
import { isAwsSessionExpiredError, toApiError } from '../../core/services/api-error';
import { CancelSlot, isCancellation } from '../../core/cancel';
import { EnvControls } from '../../components/env-controls/env-controls';
import { BusyModal } from '../../components/busy-modal/busy-modal';
import { NoticeModal } from '../../components/notice-modal/notice-modal';
import { PaginationBar } from '../../components/pagination-bar/pagination-bar';
import { TableSearch, searchable } from '../../components/table-search/table-search';
import { paginate } from '../../core/paginate';
import { StatusBadge } from '../../components/status-badge/status-badge';

/**
 * Ejecutar SQL: consultar información y migrar lo consultado.
 *
 * Son dos usos distintos sobre la misma consulta:
 *
 * 1. **Consultar** — correr una o varias sentencias de lectura contra un
 *    ambiente y ver cada resultado en su propia pestaña, en orden. Sólo se
 *    aceptan sentencias que leen, más `CALL`.
 * 2. **Migrar info** — copiar a otro ambiente todas las tablas que una consulta
 *    toca. Sólo tiene sentido con una consulta simple; con varias, el usuario
 *    tiene que elegir una y ejecutarla sola.
 */
@Component({
  selector: 'app-sql-page',
  imports: [
    EnvControls,
    StatusBadge,
    BusyModal,
    NoticeModal,
    PaginationBar,
    TableSearch,
  ],
  templateUrl: './sql.html',
  styleUrl: './sql.scss',
})
export class SqlPage {
  private readonly envService = inject(EnvironmentService);
  private readonly dbService = inject(DbService);

  readonly environments = signal<EnvironmentInfo[] | null>(null);
  readonly envs = signal<string[]>([]);
  readonly sql = signal('');
  readonly confirmChecked = signal(false);
  readonly destEnvs = signal<string[]>([]);

  readonly busy = signal(false);
  readonly busyText = signal('');
  /** Si lo que está corriendo escribe. */
  readonly busyWrites = signal(false);
  readonly error = signal<string | null>(null);
  /** Todos los resultados de la última corrida, en orden. */
  readonly results = signal<QueryResultResponse[]>([]);
  readonly activeIndex = signal(0);
  readonly migration = signal<MigrationResponse | null>(null);

  /** La operación que el modal de espera puede cortar. Ver `core/cancel`. */
  private readonly op = new CancelSlot();

  readonly noticeOpen = signal(false);
  readonly noticeTitle = signal('No se pudo consultar');

  private errorSeq = 0;
  private dismissedSeq = 0;

  openNotice(): void {
    this.noticeOpen.set(true);
  }

  private fail(message: string, title = 'No se pudo consultar'): void {
    this.error.set(message);
    this.noticeTitle.set(title);
    this.errorSeq += 1;
    if (this.errorSeq > this.dismissedSeq) this.noticeOpen.set(true);
  }

  dismissNotice(): void {
    this.dismissedSeq = this.errorSeq;
    this.noticeOpen.set(false);
  }

  readonly activeResult = computed<QueryResultResponse | null>(
    () => this.results()[this.activeIndex()] ?? null,
  );
  readonly rows = computed(() => this.activeResult()?.rows ?? []);
  readonly activeColumns = computed(() => this.activeResult()?.columns ?? []);
  readonly multiResult = computed(() => this.results().length > 1);

  /**
   * Filtro de la grilla activa: busca en **todas** las columnas, no en los nombres.
   */
  readonly gridSearch = searchable(
    () => this.rows(),
    (row) => this.activeColumns().map((c) => this.cell(row[c])),
  );

  readonly page = paginate(() => this.gridSearch.filtered());

  /** El ambiente elegido: el array es la fuente de verdad, el string se deriva. */
  readonly env = computed(() => (this.envs().length === 1 ? (this.envs()[0] ?? '') : ''));
  readonly destEnv = computed(() =>
    this.destEnvs().length === 1 ? (this.destEnvs()[0] ?? '') : '',
  );
  readonly destEnvironments = computed(() => {
    const all = this.environments();
    if (!all) return null;
    return all.filter((e) => e.env !== this.env());
  });

  /**
   * La migración sólo tiene sentido con una consulta simple que devolvió filas.
   * Con varias pestañas el usuario tiene que elegir una y ejecutarla sola.
   */
  readonly showMigrate = computed(() => this.results().length === 1 && this.rows().length > 0);
  readonly showMultiMigrateHint = computed(
    () => this.multiResult() && this.results().some((r) => (r.rows ?? []).length > 0),
  );
  readonly canMigrate = computed(
    () => !!this.destEnv() && this.destEnv() !== this.env() && this.confirmChecked(),
  );

  constructor() {
    this.envService.list().then(
      (envs) => this.environments.set(envs.environments),
      (err) => this.fail('No se pudieron cargar los ambientes: ' + toApiError(err).message),
    );
  }

  onQueryEnvChange(): void {
    this.migration.set(null);
    this.confirmChecked.set(false);
    if (this.env() && this.destEnvs().length === 1 && this.destEnvs()[0] === this.env()) {
      this.destEnvs.set([]);
    }
  }

  onDestEnvChange(): void {
    this.migration.set(null);
  }

  selectTab(index: number): void {
    if (index < 0 || index >= this.results().length) return;
    this.activeIndex.set(index);
    this.page.reset();
    this.gridSearch.query.set('');
  }

  tabLabel(r: QueryResultResponse, i: number): string {
    return (r.label && r.label.trim()) || `Consulta ${i + 1}`;
  }

  cell(value: unknown): string {
    if (value === null || value === undefined) return '—';
    if (typeof value === 'object') return JSON.stringify(value);
    return String(value);
  }

  runQuery() {
    const env = this.env();
    if (!env) {
      this.fail('Selecciona el ambiente.');
      return;
    }
    if (!this.sql().trim()) {
      this.fail('Pega la consulta que quieres ejecutar.');
      return;
    }

    this.busy.set(true);
    this.error.set(null);
    this.migration.set(null);
    this.confirmChecked.set(false);
    this.busyText.set(`Consultando ${env}...`);
    this.busyWrites.set(false);

    const run = this.op.begin();
    this.dbService
      .query({ env, code: this.sql() }, run)
      .then(
        (d: QueryResponse) => {
          if (!this.op.finish(run)) return;
          this.busy.set(false);
          const results = d.results ?? [];
          this.results.set(results);
          this.activeIndex.set(0);
          this.page.reset();
          this.gridSearch.query.set('');
          // Si todas fallaron, abrimos el primer error para no dejar la pantalla muda.
          const firstError = results.find((r) => r.error)?.error;
          if (results.length > 0 && results.every((r) => !!r.error) && firstError) {
            this.fail(firstError, 'No se pudo consultar');
          }
        },
        (err) => {
          if (!this.op.finish(run)) return;
          this.busy.set(false);
          if (isCancellation(err)) return;
          if (isAwsSessionExpiredError(err)) return;
          this.fail(toApiError(err).message);
        },
      );
  }

  private migrate(dryRun: boolean): void {
    const text = this.sql().trim();
    if (!this.destEnv()) {
      this.fail('Elige el ambiente destino.');
      return;
    }
    if (!dryRun && !this.confirmChecked()) {
      this.fail('Confirma que quieres migrar los datos a ' + this.destEnv() + '.');
      return;
    }

    this.busy.set(true);
    this.error.set(null);
    this.busyText.set(
      dryRun
        ? `Simulando la migración de ${this.env()} a ${this.destEnv()}...`
        : `Migrando datos de ${this.env()} a ${this.destEnv()}...`,
    );
    this.busyWrites.set(!dryRun);

    const run = this.op.begin();
    this.dbService
      .migrate(
        {
          env_b: this.env(),
          env_a: this.destEnv(),
          code: text,
          dry_run: dryRun,
          confirm: !dryRun,
        },
        run,
      )
      .then(
        (d) => {
          if (!this.op.finish(run)) return;
          this.busy.set(false);
          this.migration.set(d);
        },
        (err) => {
          if (!this.op.finish(run)) return;
          this.busy.set(false);
          if (isCancellation(err)) return;
          if (isAwsSessionExpiredError(err)) return;
          this.fail(toApiError(err).message, dryRun ? 'No se pudo simular' : 'No se pudo migrar');
        },
      );
  }

  cancelBusy(): void {
    if (!this.op.cancel()) return;
    this.busy.set(false);
  }

  previewMigration(): void {
    this.migrate(true);
  }

  runMigration(): void {
    this.migrate(false);
  }
}
