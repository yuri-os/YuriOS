export type EntityId = string;

/** Entities hold plain serializable component data, in stable insertion order. */
export class World {
  private readonly entities = new Map<EntityId, Map<string, unknown>>();

  spawn(id: EntityId): void {
    if (this.entities.has(id)) throw new Error(`Duplicate entity id: ${id}`);
    this.entities.set(id, new Map());
  }

  has(id: EntityId): boolean {
    return this.entities.has(id);
  }

  despawn(id: EntityId): void {
    this.entities.delete(id);
  }

  set<T>(id: EntityId, component: string, data: T): void {
    const entity = this.entities.get(id);
    if (!entity) throw new Error(`Unknown entity: ${id}`);
    entity.set(component, data);
  }

  get<T>(id: EntityId, component: string): T | undefined {
    return this.entities.get(id)?.get(component) as T | undefined;
  }

  ids(): EntityId[] {
    return [...this.entities.keys()];
  }

  query(...components: string[]): EntityId[] {
    const found: EntityId[] = [];
    for (const [id, entity] of this.entities) {
      if (components.every((c) => entity.has(c))) found.push(id);
    }
    return found;
  }

  /** Removes every entity, ready to load a saved state. */
  clear(): void {
    this.entities.clear();
  }

  serialize(): Record<EntityId, Record<string, unknown>> {
    const out: Record<EntityId, Record<string, unknown>> = {};
    for (const [id, entity] of this.entities) out[id] = structuredClone(Object.fromEntries(entity));
    return out;
  }
}
