import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { t } from "../i18n";
import type { AlbumListOrder, Order } from "../lib/source";

export function OrderSwitch<T extends Order | AlbumListOrder>({ value, options, onChange, label = t.sortOrder }: { value: T; options: readonly T[]; onChange(v: T): void; label?: string }) {
  const labels: Record<Order | AlbumListOrder, string> = { oldest: t.order_oldest, newest: t.order_newest, album: t.order_album, manual: t.order_manual };
  return <ToggleGroup type="single" variant="segmented" value={value} onValueChange={v => { if (v) onChange(v as T); }} aria-label={label} className="max-w-full">
    {options.map(v => <ToggleGroupItem key={v} value={v} className="px-2.5 sm:px-3.5">{labels[v]}</ToggleGroupItem>)}
  </ToggleGroup>;
}
