import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { t } from "../i18n";
import type { Order } from "../lib/source";

export function OrderSwitch<T extends Order>({ value, options, onChange }: { value: T; options: readonly T[]; onChange(v: T): void }) {
  const labels: Record<Order, string> = { oldest: t.order_oldest, newest: t.order_newest, album: t.order_album };
  return <ToggleGroup type="single" variant="segmented" value={value} onValueChange={v => { if (v) onChange(v as T); }} aria-label={t.sortOrder} className="max-w-full">
    {options.map(v => <ToggleGroupItem key={v} value={v} className="px-2.5 sm:px-3.5">{labels[v]}</ToggleGroupItem>)}
  </ToggleGroup>;
}
