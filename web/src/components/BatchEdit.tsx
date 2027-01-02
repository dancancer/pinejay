import { useMemo, useRef, useState } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { PlacePicker, type PlacePickerHandle } from "@/components/PlacePicker";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { api } from "../api";
import { Dialog } from "../Dialog";
import { t } from "../i18n";
import { computeSameDayPreview, computeShiftPreview } from "../lib/batchTime";
import type { CorrectResult, PlaceInput } from "../types";

export function BatchPlaceDialog({ ids, onDone, onClose, returnFocus }: {
  ids: number[];
  onDone(res: CorrectResult): void;
  onClose(): void;
  returnFocus?: HTMLElement | null;
}) {
  const picker = useRef<PlacePickerHandle>(null);
  const [q, setQ] = useState("");
  const [chosen, setChosen] = useState<PlaceInput | null>(null);
  const [skipGps, setSkipGps] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      let place = chosen;
      if (!place) {
        const resolved = await picker.current?.resolve();
        if (!resolved) { setSaving(false); return; }
        place = resolved.place;
      }
      const res = await api.correct({ photo_ids: ids, place, skip_gps: skipGps });
      onDone(res);
    } catch (e) {
      setError((e as Error).message);
      setSaving(false);
    }
  };

  return (
    <Dialog title={t.batchPlace} onClose={() => { if (!saving) onClose(); }} returnFocus={returnFocus}>
      <form onSubmit={e => { e.preventDefault(); void submit(); }}>
        <PlacePicker
          ref={picker}
          autoFocus
          disabled={saving}
          value={q}
          showList={chosen === null}
          optionTabIndex={-1}
          onValueChange={v => { setQ(v); setChosen(null); setError(""); }}
          onPick={(place, label) => { setChosen(place); setQ(label); setError(""); }}
          onEnter={() => void submit()}
          onError={setError}
        />
        <div className="mt-4 flex items-center gap-2.5">
          <Checkbox id="batch-skip-gps" checked={skipGps} disabled={saving} onCheckedChange={v => setSkipGps(Boolean(v))} />
          <Label htmlFor="batch-skip-gps" className="text-[14px] font-normal cursor-pointer">{t.batchSkipGps}</Label>
        </div>
        <ErrorMsg>{error}</ErrorMsg>
        <DialogFooter className="mt-5">
          <Button type="button" variant="secondary" disabled={saving} onClick={onClose}>{t.cancel}</Button>
          <Button type="submit" disabled={saving || (!chosen && !q.trim())}>{t.save}</Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

export function BatchTimeDialog({ ids, times, onDone, onClose, returnFocus }: {
  ids: number[];
  times: string[];
  onDone(res: CorrectResult): void;
  onClose(): void;
  returnFocus?: HTMLElement | null;
}) {
  const earliest = useMemo(() => {
    if (!times.length) return "2000-01-01T00:00:00";
    return times.reduce((a, b) => (a < b ? a : b)).slice(0, 19);
  }, [times]);
  const [mode, setMode] = useState<"shift" | "date">("shift");
  const [targetAt, setTargetAt] = useState(earliest);
  const [date, setDate] = useState(earliest.slice(0, 10));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const shiftPreview = useMemo(() => computeShiftPreview(times, targetAt), [times, targetAt]);
  const sameDayPreview = useMemo(() => computeSameDayPreview(times, date), [times, date]);
  const preview = mode === "shift" ? shiftPreview : sameDayPreview;
  const canSubmit = mode === "shift" ? (shiftPreview !== null && shiftPreview.shift_s !== 0) : sameDayPreview !== null;

  const submit = async () => {
    if (saving || !canSubmit) return;
    setSaving(true);
    setError("");
    try {
      const res = mode === "shift"
        ? await api.correct({ photo_ids: ids, shift_s: shiftPreview!.shift_s })
        : await api.correct({ photo_ids: ids, date });
      onDone(res);
    } catch (e) {
      setError((e as Error).message);
      setSaving(false);
    }
  };

  return (
    <Dialog title={t.batchTime} onClose={() => { if (!saving) onClose(); }} returnFocus={returnFocus}>
      <form onSubmit={e => { e.preventDefault(); void submit(); }}>
        <RadioGroup value={mode} onValueChange={v => { setMode(v as "shift" | "date"); setError(""); }} className="gap-2.5">
          <div className="flex items-center gap-2.5 min-h-[28px]">
            <RadioGroupItem value="shift" id="batch-time-shift" disabled={saving} />
            <Label htmlFor="batch-time-shift" className="text-[15px] font-normal cursor-pointer">{t.batchTimeShift}</Label>
          </div>
          <div className="flex items-center gap-2.5 min-h-[28px]">
            <RadioGroupItem value="date" id="batch-time-same" disabled={saving} />
            <Label htmlFor="batch-time-same" className="text-[15px] font-normal cursor-pointer">{t.batchTimeSameDay}</Label>
          </div>
        </RadioGroup>

        {mode === "shift" ? (
          <div className="mt-3.5">
            <p className="text-sm text-muted-foreground num">{t.batchEarliestNow(earliest.replace("T", " "))}</p>
            <Label htmlFor="batch-time-target" className="mt-2.5 mb-1.5 block text-sm font-normal">{t.batchEarliestReal}</Label>
            <Input id="batch-time-target" type="datetime-local" step="1" required autoFocus disabled={saving} value={targetAt} onChange={e => { setTargetAt(e.target.value); setError(""); }} />
          </div>
        ) : (
          <div className="mt-3.5">
            <Label htmlFor="batch-time-date" className="mb-1.5 block text-sm font-normal">{t.batchSameDayDate}</Label>
            <Input id="batch-time-date" type="date" required autoFocus disabled={saving} value={date} onChange={e => { setDate(e.target.value); setError(""); }} />
            <p className="mt-1.5 text-sm text-muted-foreground">{t.batchSameDayHint}</p>
          </div>
        )}

        {preview && <p className="mt-3 text-sm text-foreground num">{t.batchTimeRange(preview.from, preview.to)}</p>}
        <ErrorMsg>{error}</ErrorMsg>
        <DialogFooter className="mt-5">
          <Button type="button" variant="secondary" disabled={saving} onClick={onClose}>{t.cancel}</Button>
          <Button type="submit" disabled={saving || !canSubmit}>{t.save}</Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
