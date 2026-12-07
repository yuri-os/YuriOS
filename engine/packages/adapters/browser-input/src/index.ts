import type { InputKey } from '@yuri3d/schema';

const DEFAULT_BINDINGS: Readonly<Record<string, InputKey>> = {
  KeyW: 'forward',
  ArrowUp: 'forward',
  KeyS: 'back',
  ArrowDown: 'back',
  KeyA: 'left',
  ArrowLeft: 'left',
  KeyD: 'right',
  ArrowRight: 'right',
  ShiftLeft: 'run',
  ShiftRight: 'run',
};

export interface KeyboardSource {
  addEventListener(type: string, listener: (event: never) => void): void;
  removeEventListener(type: string, listener: (event: never) => void): void;
}

/** Reports the set of held actions, and clears it when focus leaves so no key sticks. */
export function watchKeyboard(
  target: KeyboardSource,
  onChange: (keys: InputKey[]) => void,
  bindings: Readonly<Record<string, InputKey>> = DEFAULT_BINDINGS,
): () => void {
  const pressed = new Set<string>();
  let last = '';

  const publish = () => {
    const keys = [...new Set([...pressed].map((code) => bindings[code]!))];
    const signature = [...keys].sort().join();
    if (signature === last) return;
    last = signature;
    onChange(keys);
  };

  const down = (event: KeyboardEvent) => {
    if (!Object.hasOwn(bindings, event.code)) return;
    const field = event.target as HTMLElement | null;
    if (field?.isContentEditable || field?.tagName === 'INPUT' || field?.tagName === 'TEXTAREA' || field?.tagName === 'SELECT') return;
    event.preventDefault();
    pressed.add(event.code);
    publish();
  };
  const up = (event: { code: string }) => {
    if (pressed.delete(event.code)) publish();
  };
  const clear = () => {
    pressed.clear();
    publish();
  };

  target.addEventListener('keydown', down as (event: never) => void);
  target.addEventListener('keyup', up as (event: never) => void);
  target.addEventListener('blur', clear as (event: never) => void);
  return () => {
    target.removeEventListener('keydown', down as (event: never) => void);
    target.removeEventListener('keyup', up as (event: never) => void);
    target.removeEventListener('blur', clear as (event: never) => void);
  };
}
