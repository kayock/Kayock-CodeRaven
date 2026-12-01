// Cache service.
class CacheService {
  private entries: Map<string, string>;

  constructor() {
    this.entries = new Map();
    this.warm();               // async call not awaited: consumers may read an empty cache
  }

  async warm(): Promise<void> {
    const resp = await fetch("/api/entries");
    const data = await resp.json();
    this.entries = new Map(Object.entries(data));
  }

  get(key: string): string | undefined {
    return this.entries.get(key);
  }
}

export { CacheService };
