import { Search } from 'lucide-react';
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import type { SuggestResponse } from '../api/client';
import type { StorefrontClient } from './api';

// Longer than the demo's 150 ms: a public key has a per-address request limit, which typing shares with searching.
export const SUGGEST_DELAY_MS = 250;
const SUGGEST_MIN_CHARS = 2;

type Option = { key: string; text: string; label: string | null; brand: string | null };

function optionsOf(body: SuggestResponse): Option[] {
  return [
    ...(body.suggestions ?? []).map((item, index) => ({ key: `s${index}`, text: item.text, label: item.kind === 'query' ? null : item.kind, brand: null })),
    ...(body.products ?? []).map((item) => ({ key: `p${item.product_id}`, text: item.title, label: null, brand: item.brand || null })),
  ];
}

/** The search field with type-ahead: the same ARIA combobox pattern as the demo's product search. */
export function SearchBox({ client, value, onChange, onSearch, busy }: {
  client: Pick<StorefrontClient, 'suggest'>;
  value: string;
  onChange(value: string): void;
  onSearch(text: string): void;
  busy: boolean;
}) {
  const [options, setOptions] = useState<Option[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const listId = useId();
  const optionId = (index: number) => `${listId}-option-${index}`;
  const clientRef = useRef(client); clientRef.current = client;
  // What the shopper last typed. Text chosen or set from outside (a suggested query button) fetches no suggestions.
  const typed = useRef<string | null>(null);
  const cancelSuggest = useRef<() => void>(() => undefined);

  useEffect(() => {
    if (typed.current !== value) { setOptions([]); setOpen(false); setActive(-1); return; }
    const text = value.trim();
    if (text.length < SUGGEST_MIN_CHARS) { setOptions([]); setOpen(false); setActive(-1); return; }
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const body = await clientRef.current.suggest({ query: text.slice(0, 100) }, controller.signal);
        if (controller.signal.aborted) return;
        const next = optionsOf(body);
        setOptions(next); setActive(-1); setOpen(next.length > 0);
      } catch {
        if (!controller.signal.aborted) { setOptions([]); setOpen(false); setActive(-1); }
      }
    }, SUGGEST_DELAY_MS);
    const cancel = () => { clearTimeout(timer); controller.abort(); };
    cancelSuggest.current = cancel;
    return cancel;
  }, [value]);

  function closeList() { setOpen(false); setActive(-1); }
  function submit(text: string) { typed.current = null; cancelSuggest.current(); closeList(); onSearch(text); }
  function choose(option: Option) { onChange(option.text); submit(option.text); }
  function type(next: string) { typed.current = next; onChange(next); }
  // Leaving the box also drops a pending request, so a late answer cannot reopen the list.
  function onBlur() { cancelSuggest.current(); closeList(); }
  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    const count = options.length;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!count) return;
      event.preventDefault();
      const down = event.key === 'ArrowDown';
      if (down && !open) { setOpen(true); setActive(0); return; }
      setOpen(true);
      setActive(down ? (active + 1) % count : active <= 0 ? count - 1 : active - 1);
    } else if (event.key === 'Enter') {
      if (open && options[active]) { event.preventDefault(); choose(options[active]); } else submit(value);
    } else if (event.key === 'Escape') {
      if (open) { event.preventDefault(); closeList(); } else type('');
    } else if (event.key === 'Tab') closeList();
  }
  const listOpen = open && options.length > 0;

  return <div className="search-panel">
    <div className="search-row"><Search size={21} aria-hidden="true" /><label className="sr-only" htmlFor="store-query">Search the store</label><input id="store-query" autoComplete="off" maxLength={256} role="combobox" aria-autocomplete="list" aria-expanded={listOpen} aria-controls={listId} aria-activedescendant={listOpen && active >= 0 ? optionId(active) : undefined} value={value} onChange={(event) => type(event.target.value)} onKeyDown={onKeyDown} onBlur={onBlur} placeholder="Search sofas, lamps, rugs" /><button type="button" onClick={() => submit(value)} disabled={busy || !value.trim()}>{busy ? 'Searching' : 'Search'}</button></div>
    <ul className="suggest-list" role="listbox" id={listId} aria-label="Suggestions" hidden={!listOpen}>{options.map((option, index) => <li key={option.key} id={optionId(index)} role="option" aria-selected={index === active} className={index === active ? 'suggest-option active' : 'suggest-option'} onMouseDown={(event) => event.preventDefault()} onClick={() => choose(option)}><span className="suggest-text">{option.text}</span>{option.label && <span className="suggest-kind">{option.label}</span>}{option.brand && <span className="suggest-brand">{option.brand}</span>}</li>)}</ul>
    <div className="sr-only" aria-live="polite">{listOpen ? `${options.length} ${options.length === 1 ? 'suggestion' : 'suggestions'} available` : ''}</div>
  </div>;
}
