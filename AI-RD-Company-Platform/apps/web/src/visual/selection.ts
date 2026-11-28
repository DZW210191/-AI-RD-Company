// 选中存储：全局唯一选中目标。
//
// 03b「状态单向流动」：Pixi Scene → Selection Store → React Panels。
// 选中目标全局唯一，切换选中时前一项自动失焦。

export type SelectionKind = "agent" | "room" | "lab";

export interface Selection {
  kind: SelectionKind;
  id: string;
}

type Listener = (selection: Selection | null) => void;

export class SelectionStore {
  private current: Selection | null = null;
  private readonly listeners = new Set<Listener>();
  /** 焦点返回源：详情面板关闭后焦点回到原元素。 */
  private returnFocusTo: string | null = null;

  get(): Selection | null {
    return this.current;
  }

  /** 选中一个目标。重复选中同一目标不触发通知。 */
  select(selection: Selection): void {
    if (
      this.current &&
      this.current.kind === selection.kind &&
      this.current.id === selection.id
    ) {
      return;
    }
    this.current = selection;
    this.emit();
  }

  /** 清除选中。 */
  clear(): void {
    if (!this.current) return;
    this.current = null;
    this.emit();
  }

  /** 记录焦点返回源（地图元素的 DOM id）。 */
  setReturnFocus(targetId: string | null): void {
    this.returnFocusTo = targetId;
  }

  getReturnFocus(): string | null {
    return this.returnFocusTo;
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => {
      this.listeners.delete(fn);
    };
  }

  private emit(): void {
    for (const fn of this.listeners) fn(this.current);
  }
}
