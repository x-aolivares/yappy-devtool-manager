/**
 * La copia local del catálogo de repositorios.
 *
 * No decide nada —el TTL y el refresh son del backend—, pero tiene que
 * sobrevivir a un backend caído: es lo que pinta las sugerencias de la próxima
 * carga sin esperar ni fallar. Por eso lo que se guarda tiene que ser la misma
 * forma que devuelve la API, y lo que no la tenga cuenta como "no hay copia".
 */
import { DOCUMENT } from '@angular/common';
import { TestBed } from '@angular/core/testing';
import { Api } from '../../api-gen/api';
import type { DeploymentReposResponse } from '../../api-gen/models';
import { DeploymentService } from './deployment.service';

const CATALOG: DeploymentReposResponse = {
  workspace: 'bg-ti',
  repositories: ['yappy-a', 'yappy-b'],
  fetched_at: '2026-11-27T10:00:00',
  stale: false,
};

const KEY = 'yappy.deployment-repos.v1';

/**
 * El storage en memoria que el servicio va a usar, en lugar del global.
 *
 * El servicio lee y escribe por `document.defaultView.localStorage`, así que el
 * mock se cuelga ahí. Es el mismo truco que `theme.service.spec.ts`: el runner
 * no garantiza un `localStorage` global — con jsdom en un origen opaco
 * (`about:blank`) ni siquiera existe `window.localStorage`—, y depender de un
 * global ambiental deja el resultado del test en manos del entorno y no del
 * código.
 */
const storage = new Map<string, string>();
const documentMock = {
  defaultView: {
    localStorage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => void storage.set(key, value),
      removeItem: (key: string) => void storage.delete(key),
      clear: () => storage.clear(),
    },
  },
} as unknown as Document;

describe('DeploymentService', () => {
  let respuesta: DeploymentReposResponse | null;

  beforeEach(() => {
    storage.clear();
    respuesta = CATALOG;
    TestBed.configureTestingModule({
      providers: [
        { provide: Api, useValue: { invoke: () => Promise.resolve(respuesta) } },
        { provide: DOCUMENT, useValue: documentMock },
      ],
    });
  });

  it('la copia queda guardada después de consultar', async () => {
    const service = TestBed.inject(DeploymentService);

    await service.repos();

    expect(service.cachedRepos()).toEqual(CATALOG);
  });

  it('un refresh también deja la copia, que es lo que sirve de respaldo', async () => {
    const service = TestBed.inject(DeploymentService);

    await service.repos(true);

    expect(service.cachedRepos()).toEqual(CATALOG);
  });

  it('sin nada guardado no hay copia', () => {
    expect(TestBed.inject(DeploymentService).cachedRepos()).toBeNull();
  });

  it('una copia ilegible cuenta como que no hay', () => {
    // No es un error que valga romper la pantalla: se vuelve a consultar.
    storage.set(KEY, 'esto no es json');

    expect(TestBed.inject(DeploymentService).cachedRepos()).toBeNull();
  });

  it('una copia con otra forma cuenta como que no hay', () => {
    storage.set(KEY, JSON.stringify({ repositories: 'no es una lista' }));

    expect(TestBed.inject(DeploymentService).cachedRepos()).toBeNull();
  });

  it('si la consulta falla, la copia anterior sigue ahí', async () => {
    const service = TestBed.inject(DeploymentService);
    await service.repos();
    respuesta = null;
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({
      providers: [
        { provide: Api, useValue: { invoke: () => Promise.reject(new Error('backend caído')) } },
        // El módulo nuevo arranca sin providers: sin repetir el storage se cae
        // al `localStorage` del runner, que es justo lo que no queremos.
        { provide: DOCUMENT, useValue: documentMock },
      ],
    });
    const conFallo = TestBed.inject(DeploymentService);

    await expect(conFallo.repos()).rejects.toThrow('backend caído');

    expect(conFallo.cachedRepos()).toEqual(CATALOG);
  });
});
