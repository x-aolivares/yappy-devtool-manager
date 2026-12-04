import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { NgTemplateOutlet } from '@angular/common';
import {
  DeploymentFlow,
  DeploymentFlowUpsert,
  DeploymentLibraryInfo,
  DeploymentsBranchesResponse,
  DeploymentEnvInfo,
  EnvironmentInfo,
} from '../../api-gen/models';
import { DeploymentService } from '../../core/services/deployment.service';
import { EnvironmentService } from '../../core/services/environment.service';
import { toApiError } from '../../core/services/api-error';
import { explainDeploymentFailure, FailureExplained } from '../../core/deployment-help';
import { awsEnvironments } from '../../core/format';
import { CancelSlot, isCancellation } from '../../core/cancel';
import { BusyModal } from '../../components/busy-modal/busy-modal';
import { NoticeModal } from '../../components/notice-modal/notice-modal';
import { RepoPicker } from '../../components/repo-picker/repo-picker';
import { copyText } from '../../core/copy';

type DeploymentMode = 'repo' | 'flow' | 'library';

/** Qué mostrar cuando BITBUCKET_SPECIAL_DEFINITIONS no existe, está vacía o no es JSON. */
const EMPTY_LIBRARIES_HELP: FailureExplained = {
  title: 'BITBUCKET_SPECIAL_DEFINITIONS está vacía',
  detail:
    'No hay librerías configuradas: la variable no existe, está vacía o no es un JSON válido.',
  steps: [
    'Abrí backend/config/env.base y agregá la variable BITBUCKET_SPECIAL_DEFINITIONS.',
    'Es un JSON en una sola línea: una lista de definiciones con default_branch, language y repositories.',
    'Reiniciá `yappy web` para que lea el archivo y volvé a entrar a Librería.',
  ],
  snippet:
    'BITBUCKET_SPECIAL_DEFINITIONS=[{"default_branch":"master","language":"JAVA","repositories":["yappy-common-backend-library"]}]',
};

interface FlowDraft {
  id: string | null;
  name: string;
  repos: string[];
}

interface FlowEnvRow {
  repo: string;
  row: DeploymentEnvInfo | null;
  error: string | null;
  defaultBranch: string | null;
  version: string | null;
}

interface FlowEnvGroup {
  env: string;
  region: string | null;
  rows: FlowEnvRow[];
}

@Component({
  selector: 'app-deployments-page',
  standalone: true,
  imports: [BusyModal, NoticeModal, RepoPicker, NgTemplateOutlet],
  templateUrl: './deployments.html',
  host: {
    '(document:keydown.escape)': 'onEscape()',
  },
})
export class DeploymentsPage {
  private readonly api = inject(DeploymentService);
  private readonly envApi = inject(EnvironmentService);
  private readonly slot = new CancelSlot();

  mode = signal<DeploymentMode>('flow');

  repo = signal('');
  busy = signal(false);
  data = signal<DeploymentsBranchesResponse | null>(null);
  result = this.data;
  error = signal('');
  failure = signal<FailureExplained | null>(null);
  copied = signal(false);

  worktreeModalOpen = signal(false);
  worktreeEnv = signal('');
  worktreeRegion = signal<string | null>(null);
  worktreeContext = signal('');
  worktreeRows = signal<FlowEnvRow[]>([]);
  worktreeName = signal('');
  worktreeCommands = signal('');
  worktreeOmitted = signal<{ repo: string; reason: string }[]>([]);
  worktreeCopied = signal(false);
  worktreeGenerated = signal(false);

  flows = signal<DeploymentFlow[]>([]);
  flowsError = signal('');
  selectedFlowId = signal('');
  flowBusy = signal(false);
  flowError = signal('');
  flowGroups = signal<FlowEnvGroup[]>([]);
  flowQueriedName = signal('');

  // El modo repositorio se dibuja con la misma tabla que el modo flujo: una por
  // ambiente, con el repo como fila. Así las dos vistas no se separan.
  repoGroups = computed<FlowEnvGroup[]>(() => {
    const data = this.result();
    if (!data) return [];
    return (data.environments ?? []).map((row) => ({
      env: row.env,
      region: row.region ?? null,
      rows: [{ repo: data.repo, row, error: null, defaultBranch: data.default_branch ?? null, version: row.version ?? null }],
    }));
  });

  modalOpen = signal(false);
  modalNotice = signal(false);
  draft = signal<FlowDraft | null>(null);
  draftName = signal('');
  draftRepoSearch = signal('');
  nameError = signal('');
  reposErrorField = signal('');
  savingFlow = signal(false);

  repos = signal<string[] | null>(null);
  reposFetchedAt = signal<string | null>(null);
  reposLoading = signal(false);
  reposError = signal('');
  reposStale = signal(false);

  environments = signal<EnvironmentInfo[] | null>(null);
  envs = signal<string[]>([]);
  envLoading = signal(false);

  availableEnvs = computed(() => awsEnvironments(this.environments() ?? []) ?? []);
  allSelected = computed(() => {
    const all = this.availableEnvs().map((e) => e.env);
    const sel = this.envs();
    return all.length > 0 && all.every((e) => sel.includes(e));
  });
  selectedFlow = computed(() => this.flows().find((f) => f.id === this.selectedFlowId()) ?? null);
  canSaveFlow = computed(() => {
    const d = this.draft();
    if (!d) return false;
    const name = this.draftName().trim();
    if (!name) return false;
    if (this.duplicateName(name, d.id)) return false;
    return d.repos.length >= 2;
  });
  filteredRepoResults = computed(() => {
    const d = this.draft();
    if (!d) return [];
    const term = this.draftRepoSearch().trim().toLowerCase();
    const source = this.repos() ?? [];
    return source.filter((r) => r.toLowerCase().includes(term)).slice(0, 8);
  });

  constructor() {
    this.loadEnvironments();
    this.loadRepos();
    this.loadFlows();
    inject(DestroyRef).onDestroy(() => this.slot.cancel());
  }

  libraries = signal<DeploymentLibraryInfo[]>([]);
  librariesLoading = signal(false);
  librariesError = signal('');

  setMode(mode: DeploymentMode): void {
    this.mode.set(mode);
    this.error.set('');
    this.failure.set(null);
    this.flowError.set('');
    if (mode === 'flow' && this.flows().length === 0 && !this.modalOpen()) {
      this.openCreateFlow(true);
    }
    if (mode === 'library' && this.libraries().length === 0 && !this.librariesLoading()) {
      this.loadLibraries();
    }
  }

  toggleAll(): void {
    const all = this.availableEnvs().map((e) => e.env);
    this.envs.set(this.envs().length > 0 ? [] : all);
  }

  setAllEnvs(all: boolean): void {
    const names = this.availableEnvs().map((e) => e.env);
    this.envs.set(all ? names : []);
  }

  toggleEnv(name: string): void {
    const cur = this.envs();
    this.envs.set(cur.includes(name) ? cur.filter((e) => e !== name) : [...cur, name]);
  }

  loadEnvironments(): void {
    this.envLoading.set(true);
    this.envApi.list()
      .then((res) => {
        this.environments.set(awsEnvironments(res.environments) ?? []);
      })
      .catch((err) => {
        this.environments.set(null);
        this.error.set(toApiError(err).message);
      })
      .finally(() => this.envLoading.set(false));
  }

  private loadRepos(refresh = false): void {
    if (!refresh) {
      const cached = this.api.cachedRepos();
      if (cached) this.applyRepos(cached);
    }
    this.reposLoading.set(true);
    this.reposError.set('');
    this.api.repos(refresh)
      .then((res) => this.applyRepos(res))
      .catch((err) => {
        if (this.repos() !== null) {
          this.reposStale.set(true);
          this.reposError.set(toApiError(err).message);
          return;
        }
        this.reposError.set(toApiError(err).message);
      })
      .finally(() => this.reposLoading.set(false));
  }

  private applyRepos(res: { repositories: string[]; fetched_at?: string | null; stale?: boolean | null }): void {
    this.repos.set(res.repositories);
    this.reposFetchedAt.set(res.fetched_at ?? null);
    this.reposStale.set(!!res.stale);
  }

  refreshRepos(): void {
    this.loadRepos(true);
  }

  reposAge(): string {
    const iso = this.reposFetchedAt();
    if (!iso) return 'sin fecha';
    const delta = Date.now() - new Date(iso).getTime();
    if (!Number.isFinite(delta) || delta < 0) return 'recién';
    const minutes = Math.floor(delta / 60_000);
    if (minutes < 1) return 'recién';
    if (minutes < 60) return `hace ${minutes} min`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `hace ${hours} h`;
    const days = Math.floor(hours / 24);
    return days === 1 ? 'hace 1 día' : `hace ${days} días`;
  }

  async search(): Promise<void> {
    const repo = this.repo().trim();
    if (!repo) {
      this.failure.set({
        title: 'Falta el repositorio',
        detail: 'Elegí un repositorio para consultar.',
        steps: [],
      });
      return;
    }

    this.busy.set(true);
    this.error.set('');
    this.failure.set(null);
    this.data.set(null);
    const signal = this.slot.begin();

    try {
      let envs: string[] | undefined;
      if (this.mode() === 'library') {
        envs = undefined;
      } else {
        const known = new Set(this.availableEnvs().map((e) => e.env));
        const selected = this.envs().filter((e) => known.has(e));
        envs = selected.length ? selected : undefined;
      }
      const res = await this.api.branches(repo, envs, signal);
      if (!this.slot.finish(signal)) return;
      this.busy.set(false);
      this.data.set(res);
    } catch (err) {
      if (!this.slot.finish(signal)) return;
      this.busy.set(false);
      if (isCancellation(err)) return;
      this.applyError(err, repo);
    }
  }

  private applyError(err: unknown, _repo: string): void {
    const apiErr = toApiError(err);
    this.error.set(apiErr.message);
    this.failure.set(
      explainDeploymentFailure(err instanceof HttpErrorResponse ? err.status : undefined, apiErr.message),
    );
  }

  cancelSearch(): void {
    if (!this.slot.cancel()) return;
    this.busy.set(false);
    this.flowBusy.set(false);
  }

  cancelBusy(): void {
    this.cancelSearch();
  }

  explainRow(row: DeploymentEnvInfo): void {
    this.failure.set(explainDeploymentFailure(502, row.message ?? ''));
  }

  copy(text: string | null | undefined): void {
    if (text) copyText(text);
  }

  copySnippet(text: string): void {
    copyText(text);
    this.copied.set(true);
    setTimeout(() => this.copied.set(false), 1500);
  }

  openWorktreeModal(env: string, region: string | null, rows: FlowEnvRow[], context: string): void {
    this.worktreeEnv.set(env);
    this.worktreeRegion.set(region);
    this.worktreeContext.set(context);
    this.worktreeRows.set(rows);
    this.worktreeName.set('');
    this.worktreeCommands.set('');
    this.worktreeOmitted.set([]);
    this.worktreeGenerated.set(false);
    this.worktreeCopied.set(false);
    this.worktreeModalOpen.set(true);
  }

  openLibraryWorktreeModal(): void {
    const rows = this.libraries().map((lib) => ({
      repo: lib.repo,
      row: lib.error ? null : ({
        env: 'library',
        region: null,
        image: null,
        status: 'ok',
        branch: lib.default_branch ?? null,
        commit: lib.default_branch_commit ?? null,
        bitbucket_branch_url: lib.bitbucket_default_branch_url ?? null,
        pipeline_id: null,
        commit_subject: null,
        tag: null,
        source_pipeline_id: null,
        branch_from_pipeline: null,
        pipeline_url: null,
        task_definition_url: null,
        service_url: null,
        message: null,
      } as DeploymentEnvInfo),
      error: lib.error ?? null,
      defaultBranch: lib.default_branch ?? null,
      version: lib.version ?? null,
    }));
    this.openWorktreeModal('librerías', null, rows as any, '');
  }

  closeWorktreeModal(): void {
    this.worktreeModalOpen.set(false);
  }

  generateWorktreeCommands(): void {
    const workBranch = this.worktreeName().trim();
    const rows = this.worktreeRows();
    if (!workBranch) {
      this.worktreeCommands.set('# Escribe el nombre del worktree para generar los comandos.');
      this.worktreeOmitted.set(rows.map((r) => ({ repo: r.repo, reason: 'Nombre del worktree vacío.' })));
      this.worktreeGenerated.set(true);
      this.worktreeCopied.set(false);
      return;
    }
    const generated: string[] = [];
    const omitted: { repo: string; reason: string }[] = [];
    for (const item of rows) {
      const branch = item.row?.branch ?? null;
      if (!branch) {
        const reason = item.error || item.row?.message || 'Sin rama desplegada en este ambiente.';
        omitted.push({ repo: item.repo, reason });
        continue;
      }
      const defaultBranch = item.defaultBranch || 'master';
      const safeWork = workBranch.replace(/"/g, '\\"');
      const safeDefault = defaultBranch.replace(/"/g, '\\"');
      const safeRelease = branch.replace(/"/g, '\\"');
      generated.push(
        `gaw-all "${item.repo}$" --default-branch ${safeDefault} --work-branch ${safeWork} --release-branch ${safeRelease}`,
      );
    }
    this.worktreeCommands.set(generated.length ? generated.join('\n') : '# No hay repos con rama desplegada en este ambiente.');
    this.worktreeOmitted.set(omitted);
    this.worktreeGenerated.set(true);
    this.worktreeCopied.set(false);
  }

  copyWorktreeCommands(): void {
    const text = this.worktreeCommands();
    if (!text || text.startsWith('#')) return;
    copyText(text);
    this.worktreeCopied.set(true);
    setTimeout(() => this.worktreeCopied.set(false), 1500);
  }

  closeFailure(): void {
    this.failure.set(null);
  }

  async loadLibraries(): Promise<void> {
    this.librariesLoading.set(true);
    this.librariesError.set('');
    const signal = this.slot.begin();
    try {
      const res = await this.api.libraries(signal);
      if (!this.slot.finish(signal)) return;
      this.librariesLoading.set(false);
      const items = res.libraries ?? [];
      this.libraries.set(items);
      if (!items.length) this.failure.set(EMPTY_LIBRARIES_HELP);
    } catch (err) {
      if (!this.slot.finish(signal)) return;
      this.librariesLoading.set(false);
      if (isCancellation(err)) return;
      this.librariesError.set(toApiError(err).message);
    }
  }

  // --- Flows ---------------------------------------------------------------

  loadFlows(): void {
    this.flowsError.set('');
    this.api.listFlows()
      .then((res) => {
        this.flows.set(res.flows);
        if (!this.selectedFlowId() && res.flows.length > 0) {
          this.selectedFlowId.set(res.flows[0]?.id ?? '');
        } else if (this.selectedFlowId() && !res.flows.some((f) => f.id === this.selectedFlowId())) {
          this.selectedFlowId.set(res.flows[0]?.id ?? '');
        }
        if (this.mode() === 'flow' && res.flows.length === 0 && !this.modalOpen()) {
          this.openCreateFlow(true);
        }
      })
      .catch((err) => {
        this.flowsError.set(toApiError(err).message);
      });
  }

  onFlowChange(id: string): void {
    this.selectedFlowId.set(id);
    this.flowError.set('');
  }

  openCreateFlow(fromEmpty = false): void {
    this.draft.set({ id: null, name: '', repos: [] });
    this.draftName.set('');
    this.draftRepoSearch.set('');
    this.nameError.set('');
    this.reposErrorField.set('');
    this.modalNotice.set(fromEmpty);
    this.modalOpen.set(true);
    setTimeout(() => document.getElementById('flow-name')?.focus(), 0);
  }

  openEditFlow(): void {
    const flow = this.selectedFlow();
    if (!flow) return;
    this.draft.set({ id: flow.id, name: flow.name, repos: [...flow.repos] });
    this.draftName.set(flow.name);
    this.draftRepoSearch.set('');
    this.nameError.set('');
    this.reposErrorField.set('');
    this.modalNotice.set(false);
    this.modalOpen.set(true);
    setTimeout(() => document.getElementById('flow-name')?.focus(), 0);
  }

  closeModal(): void {
    this.modalOpen.set(false);
    this.modalNotice.set(false);
    this.draft.set(null);
    this.savingFlow.set(false);
  }

  onEscape(): void {
    if (this.worktreeModalOpen()) {
      this.closeWorktreeModal();
      return;
    }
    if (this.modalOpen()) this.closeModal();
  }

  onDraftNameChange(value: string): void {
    this.draftName.set(value);
    this.validateDraft();
  }

  onDraftRepoSearch(value: string): void {
    this.draftRepoSearch.set(value);
  }

  addRepoToDraft(repo: string): void {
    const d = this.draft();
    if (!d || d.repos.includes(repo)) return;
    this.draft.set({ ...d, repos: [...d.repos, repo] });
    this.draftRepoSearch.set('');
    this.validateDraft();
  }

  removeRepoFromDraft(repo: string): void {
    const d = this.draft();
    if (!d) return;
    this.draft.set({ ...d, repos: d.repos.filter((r) => r !== repo) });
    this.validateDraft();
  }

  private duplicateName(name: string, ownId: string | null): boolean {
    const needle = name.trim().toLowerCase();
    return this.flows().some((f) => f.id !== ownId && f.name.trim().toLowerCase() === needle);
  }

  validateDraft(): void {
    const d = this.draft();
    if (!d) return;
    const name = this.draftName().trim();
    if (!name) this.nameError.set('El nombre es obligatorio.');
    else if (this.duplicateName(name, d.id)) this.nameError.set('Ya existe un flujo con ese nombre.');
    else this.nameError.set('');
    this.reposErrorField.set(d.repos.length < 2 ? 'Mínimo 2 repositorios para guardar el flujo.' : '');
  }

  async saveFlow(): Promise<void> {
    const d = this.draft();
    if (!d) return;
    this.validateDraft();
    if (!this.canSaveFlow()) return;
    const payload: DeploymentFlowUpsert = { name: this.draftName().trim(), repos: [...d.repos] };
    this.savingFlow.set(true);
    try {
      const saved = d.id
        ? await this.api.updateFlow(d.id, payload)
        : await this.api.createFlow(payload);
      await this.reloadFlows(saved.id);
      this.closeModal();
    } catch (err) {
      const msg = toApiError(err).message;
      if (msg.toLowerCase().includes('ya existe')) this.nameError.set(msg);
      else this.flowError.set(msg);
    } finally {
      this.savingFlow.set(false);
    }
  }

  async deleteFlow(): Promise<void> {
    const d = this.draft();
    if (!d?.id) return;
    this.savingFlow.set(true);
    try {
      await this.api.deleteFlow(d.id);
      await this.reloadFlows(null);
      this.closeModal();
    } catch (err) {
      this.flowError.set(toApiError(err).message);
      this.savingFlow.set(false);
    }
  }

  private async reloadFlows(selectId: string | null): Promise<void> {
    const res = await this.api.listFlows();
    this.flows.set(res.flows);
    if (selectId && res.flows.some((f) => f.id === selectId)) this.selectedFlowId.set(selectId);
    else this.selectedFlowId.set(res.flows[0]?.id ?? '');
  }

  async searchFlow(): Promise<void> {
    const flow = this.selectedFlow();
    if (!flow) return;
    const known = new Set(this.availableEnvs().map((e) => e.env));
    const selected = this.envs().filter((e) => known.has(e));
    if (!selected.length) {
      this.flowError.set('Seleccioná al menos un ambiente.');
      return;
    }

    this.flowBusy.set(true);
    this.flowError.set('');
    this.flowGroups.set([]);
    this.flowQueriedName.set(flow.name);
    const signal = this.slot.begin();

    try {
      const results = await Promise.allSettled(
        flow.repos.map((repo) => this.api.branches(repo, selected, signal)),
      );
      if (!this.slot.finish(signal)) return;
      this.flowBusy.set(false);
      if (signal.aborted) return;

      const byEnv = new Map<string, FlowEnvGroup>();
      selected.forEach((env) => byEnv.set(env, { env, region: null, rows: [] }));

      results.forEach((result, idx) => {
        const repo = flow.repos[idx];
        if (!repo) return;
        if (result.status === 'rejected') {
          if (isCancellation(result.reason)) return;
          const msg = toApiError(result.reason).message;
          selected.forEach((env) => {
            const g = byEnv.get(env);
            if (g) g.rows.push({ repo, row: null, error: msg, defaultBranch: null, version: null });
          });
          return;
        }

        const res = result.value;
        const defaultBranch = res.default_branch ?? null;
        if (res.kind === 'library') {
          selected.forEach((env) => {
            const g = byEnv.get(env);
            if (!g) return;
            g.rows.push({
              repo,
              row: {
                env,
                region: null,
                image: null,
                status: 'ok',
                branch: res.default_branch ?? null,
                commit: res.default_branch_commit ?? null,
                bitbucket_branch_url: res.bitbucket_default_branch_url ?? null,
                pipeline_id: null,
                commit_subject: null,
                tag: null,
                source_pipeline_id: null,
                branch_from_pipeline: null,
                pipeline_url: null,
                task_definition_url: null,
                service_url: null,
                message: null,
              },
              error: null,
              defaultBranch,
              version: res.version ?? null,
            });
          });
          return;
        }
        selected.forEach((env) => {
          const g = byEnv.get(env);
          if (!g) return;
          const row = (res.environments ?? []).find((e) => e.env === env) ?? null;
          if (row?.region && !g.region) g.region = row.region;
          g.rows.push({
            repo,
            row,
            error: row ? null : 'Sin datos para este ambiente.',
            defaultBranch,
            version: row?.version ?? null,
          });
        });
      });

      this.flowGroups.set(selected.map((env) => byEnv.get(env)!));
    } catch {
      if (!this.slot.finish(signal)) return;
      this.flowBusy.set(false);
    }
  }
}