/** Named save slots in IndexedDB. Each write is one transaction, so a failure leaves the old save. */
const DB_NAME = 'yuri3d-saves';
const STORE = 'slots';

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error('Could not open save storage'));
  });
}

async function withStore<T>(mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await open();
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction(STORE, mode);
      const request = run(transaction.objectStore(STORE));
      // Resolving on the transaction, not the request, means the data has been committed.
      transaction.oncomplete = () => resolve(request.result);
      transaction.onerror = () => reject(transaction.error ?? new Error('Save storage failed'));
      transaction.onabort = () => reject(transaction.error ?? new Error('Save was aborted, possibly because storage is full'));
    });
  } finally {
    db.close();
  }
}

export const writeSave = (slot: string, save: unknown): Promise<IDBValidKey> => withStore('readwrite', (store) => store.put(save, slot));
export const readSave = (slot: string): Promise<unknown> => withStore('readonly', (store) => store.get(slot));
export const deleteSave = (slot: string): Promise<undefined> => withStore('readwrite', (store) => store.delete(slot));
export const listSaves = (): Promise<IDBValidKey[]> => withStore('readonly', (store) => store.getAllKeys());
