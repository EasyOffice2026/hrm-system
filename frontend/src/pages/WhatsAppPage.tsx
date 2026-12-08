import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { MessageCircle, Languages, Send, RefreshCw, RotateCcw, Ban, Users, History, ArrowLeft } from "lucide-react";
import { apiGet } from "../contexts/api";
import { useBrand } from "../contexts/BrandContext";
import { PageHeader, Card, EmptyState, Badge } from "../components/ui";
import { toastError, toastSuccess } from "../components/toastStore";
import { WaStatusBadge } from "../components/whatsapp";
import { apiJson, fmtTime, isRtl, langLabel, useWhatsApp, type WaMessage } from "../components/whatsappApi";

interface Recipient {
  id: number; staff_no: string; name: string; name_ar: string; branch_id: number; branch: string;
  position: string; department: string; nationality: string; language: string; phone: string;
  valid_phone: boolean; opt_in: boolean; active: boolean; in_window: boolean;
}
interface Counts { queued: number; sending: number; sent: number; delivered: number; read: number; failed: number; cancelled: number; }
interface Broadcast {
  id: number; title: string; source_text: string; translations: Record<string, string>; total: number;
  status: string; scheduled_at: string | null; created_at: string | null; completed_at: string | null;
  created_by: string; counts: Counts; messages?: WaMessage[]; skipped?: number;
}
interface Branch { id: number; name: string; name_ar?: string; }

const sendableOf = (r: Recipient) => r.valid_phone && r.opt_in;

export default function WhatsAppPage() {
  const { t, i18n } = useTranslation();
  const { selectedBrand } = useBrand();
  const wa = useWhatsApp();
  const [view, setView] = useState<"compose" | "history">("compose");
  const [detailId, setDetailId] = useState<number | null>(null);

  if (!selectedBrand) {
    return <EmptyState icon={MessageCircle} title={t("select_company")} />;
  }
  if (!wa.can_send) {
    return (
      <div>
        <PageHeader title={t("wa_title")} icon={MessageCircle} />
        <EmptyState icon={MessageCircle} title={wa.enabled ? t("wa_no_permission") : t("wa_not_enabled")} />
      </div>
    );
  }
  const brandName = i18n.language === "ar" ? (selectedBrand.name_ar || selectedBrand.name_en) : selectedBrand.name_en;
  return (
    <div>
      <PageHeader title={t("wa_title")} subtitle={brandName} icon={MessageCircle} actions={
        <div className="inline-flex rounded-lg border bg-white p-0.5">
          <button onClick={() => { setView("compose"); setDetailId(null); }}
            className={`px-3 py-1.5 text-sm rounded-md inline-flex items-center gap-1.5 ${view === "compose" ? "bg-emerald-600 text-white" : "text-gray-600"}`}>
            <Send size={14} /> {t("wa_new_broadcast")}
          </button>
          <button onClick={() => setView("history")}
            className={`px-3 py-1.5 text-sm rounded-md inline-flex items-center gap-1.5 ${view === "history" ? "bg-emerald-600 text-white" : "text-gray-600"}`}>
            <History size={14} /> {t("wa_history")}
          </button>
        </div>
      } />
      {view === "compose"
        ? <Compose brandId={selectedBrand.id} languages={wa.languages} translationAvailable={wa.translation_available}
            onSent={(id) => { setView("history"); setDetailId(id); }} />
        : detailId
          ? <BroadcastDetail id={detailId} languages={wa.languages} onBack={() => setDetailId(null)} />
          : <BroadcastList brandId={selectedBrand.id} onOpen={setDetailId} />}
    </div>
  );
}

function Compose({ brandId, languages, translationAvailable, onSent }: {
  brandId: number; languages: { code: string; name: string; native: string; rtl: boolean }[];
  translationAvailable: boolean; onSent: (id: number) => void;
}) {
  const { t, i18n } = useTranslation();
  const [branches, setBranches] = useState<Branch[]>([]);
  const [rows, setRows] = useState<Recipient[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [filters, setFilters] = useState({ branch_id: "", department: "", nationality: "", language: "", position: "", include_inactive: false });
  const [allEmployees, setAllEmployees] = useState<Recipient[]>([]);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [translations, setTranslations] = useState<Record<string, string>>({});
  const [translatedFrom, setTranslatedFrom] = useState("");
  const [schedule, setSchedule] = useState(false);
  const [scheduledAt, setScheduledAt] = useState("");
  const [busy, setBusy] = useState<"" | "translate" | "send">("");

  useEffect(() => { apiGet(`/api/branches/?brand_id=${brandId}`).then(setBranches).catch(() => setBranches([])); }, [brandId]);
  useEffect(() => {
    apiGet(`/api/whatsapp/recipients?brand_id=${brandId}&include_inactive=true`)
      .then(d => setAllEmployees(d.recipients || [])).catch(() => setAllEmployees([]));
  }, [brandId]);

  const load = useCallback(async () => {
    const p = new URLSearchParams({ brand_id: String(brandId) });
    Object.entries(filters).forEach(([k, v]) => { if (v !== "" && v !== false) p.set(k, String(v)); });
    try {
      const d = await apiGet(`/api/whatsapp/recipients?${p.toString()}`);
      const list: Recipient[] = d.recipients || [];
      setRows(list);
      setSelected(new Set(list.filter(sendableOf).map(r => r.id)));
    } catch { setRows([]); }
    setLoaded(true);
  }, [brandId, filters]);
  useEffect(() => { load(); }, [load]);

  const options = useMemo(() => {
    const uniq = (f: (r: Recipient) => string) => Array.from(new Set(allEmployees.map(f).filter(Boolean))).sort();
    return { departments: uniq(r => r.department), nationalities: uniq(r => r.nationality), positions: uniq(r => r.position) };
  }, [allEmployees]);

  const chosen = rows.filter(r => selected.has(r.id) && sendableOf(r));
  const breakdown = useMemo(() => {
    const c: Record<string, number> = {};
    chosen.forEach(r => { c[r.language] = (c[r.language] || 0) + 1; });
    return c;
  }, [chosen]);
  const neededLangs = Object.keys(breakdown).sort();
  const sendableRows = rows.filter(sendableOf);
  const allSelected = sendableRows.length > 0 && sendableRows.every(r => selected.has(r.id));
  const stale = translatedFrom !== text.trim();
  const missingLangs = neededLangs.filter(l => !(translations[l] || "").trim());

  const toggle = (id: number) => setSelected(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const toggleAll = () => setSelected(allSelected ? new Set() : new Set(sendableRows.map(r => r.id)));

  const translate = async () => {
    if (!text.trim() || neededLangs.length === 0) return;
    setBusy("translate");
    try {
      const d = await apiJson("/api/whatsapp/translate-preview", "POST", { brand_id: brandId, text, languages: neededLangs });
      setTranslations(d.translations || {});
      setTranslatedFrom(text.trim());
    } catch (e) { toastError((e as Error).message); }
    setBusy("");
  };

  const send = async () => {
    if (!text.trim() || chosen.length === 0) return;
    const when = schedule && scheduledAt ? new Date(scheduledAt) : null;
    if (when && when.getTime() <= Date.now()) { toastError(t("wa_schedule_past")); return; }
    const summary = when
      ? t("wa_confirm_schedule", { count: chosen.length, when: when.toLocaleString() })
      : t("wa_confirm_broadcast", { count: chosen.length });
    if (!window.confirm(summary)) return;
    if (chosen.length > 10 && !window.confirm(t("wa_confirm_large", { count: chosen.length }))) return;
    setBusy("send");
    try {
      const b = await apiJson("/api/whatsapp/broadcast", "POST", {
        brand_id: brandId, title, text, employee_ids: chosen.map(r => r.id),
        translations: stale ? {} : translations, filters, confirmed: true,
        scheduled_at: when ? when.toISOString() : null,
      });
      toastSuccess(when ? t("wa_broadcast_scheduled") : t("wa_broadcast_queued"));
      setText(""); setTitle(""); setTranslations({}); setTranslatedFrom("");
      onSent(b.id);
    } catch (e) { toastError((e as Error).message); }
    setBusy("");
  };

  const sel = "w-full px-3 py-2 border rounded-lg text-sm bg-white";
  return (
    <div className="grid grid-cols-1 xl:grid-cols-5 gap-5">
      <div className="xl:col-span-3 space-y-5">
        <Card title={t("wa_recipients")} actions={
          <button onClick={load} className="p-1.5 rounded-md text-gray-500 hover:bg-gray-100" title={t("refresh")}><RefreshCw size={15} /></button>
        }>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-3 mb-4">
            <select value={filters.branch_id} onChange={e => setFilters(f => ({ ...f, branch_id: e.target.value }))} className={sel}>
              <option value="">{t("wa_all_branches")}</option>
              {branches.map(b => <option key={b.id} value={b.id}>{i18n.language === "ar" ? (b.name_ar || b.name) : b.name}</option>)}
            </select>
            <select value={filters.department} onChange={e => setFilters(f => ({ ...f, department: e.target.value }))} className={sel}>
              <option value="">{t("wa_all_departments")}</option>
              {options.departments.map(d => <option key={d} value={d}>{d}</option>)}
            </select>
            <select value={filters.position} onChange={e => setFilters(f => ({ ...f, position: e.target.value }))} className={sel}>
              <option value="">{t("wa_all_roles")}</option>
              {options.positions.map(d => <option key={d} value={d}>{d}</option>)}
            </select>
            <select value={filters.nationality} onChange={e => setFilters(f => ({ ...f, nationality: e.target.value }))} className={sel}>
              <option value="">{t("wa_all_nationalities")}</option>
              {options.nationalities.map(d => <option key={d} value={d}>{d}</option>)}
            </select>
            <select value={filters.language} onChange={e => setFilters(f => ({ ...f, language: e.target.value }))} className={sel}>
              <option value="">{t("wa_all_languages")}</option>
              {languages.map(l => <option key={l.code} value={l.code}>{l.name} · {l.native}</option>)}
            </select>
            <label className="inline-flex items-center gap-2 text-sm px-1">
              <input type="checkbox" checked={filters.include_inactive} onChange={e => setFilters(f => ({ ...f, include_inactive: e.target.checked }))} />
              {t("wa_include_inactive")}
            </label>
          </div>
          <div className="flex items-center justify-between text-sm mb-2">
            <label className="inline-flex items-center gap-2 font-medium">
              <input type="checkbox" checked={allSelected} onChange={toggleAll} disabled={sendableRows.length === 0} />
              {t("wa_message_everyone")} ({sendableRows.length})
            </label>
            <span className="text-gray-500">{t("wa_selected_count", { count: chosen.length, total: rows.length })}</span>
          </div>
          <div className="border rounded-lg max-h-[420px] overflow-y-auto divide-y">
            {!loaded ? <div className="p-6 text-center text-sm text-gray-400">...</div>
              : rows.length === 0 ? <EmptyState icon={Users} title={t("no_data")} />
              : rows.map(r => {
                const ok = sendableOf(r);
                return (
                  <label key={r.id} className={`flex items-center gap-3 px-3 py-2 text-sm ${ok ? "cursor-pointer hover:bg-gray-50" : "opacity-60"}`}>
                    <input type="checkbox" disabled={!ok} checked={ok && selected.has(r.id)} onChange={() => toggle(r.id)} />
                    <div className="min-w-0 flex-1">
                      <div className="font-medium truncate" dir="auto">{i18n.language === "ar" ? (r.name_ar || r.name) : r.name}</div>
                      <div className="text-xs text-gray-500 truncate">{[r.position, r.department, r.branch].filter(Boolean).join(" · ")}</div>
                    </div>
                    <span className="text-xs text-gray-500 hidden sm:inline" dir="ltr">{r.phone || "—"}</span>
                    <Badge tone="blue">{r.language.toUpperCase()}</Badge>
                    {!r.valid_phone && <Badge tone="red">{t("wa_no_number")}</Badge>}
                    {r.valid_phone && !r.opt_in && <Badge tone="amber">{t("wa_opted_out")}</Badge>}
                    {!r.active && <Badge tone="gray">{t("inactive")}</Badge>}
                  </label>
                );
              })}
          </div>
        </Card>
      </div>

      <div className="xl:col-span-2 space-y-5">
        <Card title={t("wa_message")}>
          <div className="space-y-3">
            <input value={title} onChange={e => setTitle(e.target.value)} placeholder={t("wa_broadcast_title")}
              className="w-full px-3 py-2 border rounded-lg text-sm" />
            <textarea value={text} onChange={e => setText(e.target.value)} rows={6} maxLength={4000} dir="auto"
              placeholder={t("wa_message_placeholder")} className="w-full px-3 py-2 border rounded-lg text-sm" />
            <p className="text-xs text-gray-500">{t("wa_placeholders_hint")}</p>
            <div className="rounded-lg bg-gray-50 p-3 text-sm">
              <div className="font-medium mb-1">{t("wa_language_breakdown")}</div>
              {neededLangs.length === 0 ? <div className="text-gray-400 text-xs">—</div> : (
                <div className="flex flex-wrap gap-1.5">
                  {neededLangs.map(l => <Badge key={l} tone="navy">{langLabel(languages, l)}: {breakdown[l]}</Badge>)}
                </div>
              )}
            </div>
            <button onClick={translate} disabled={!text.trim() || neededLangs.length === 0 || busy !== "" || !translationAvailable}
              className="btn btn-secondary w-full inline-flex items-center justify-center gap-1.5">
              <Languages size={15} /> {busy === "translate" ? "..." : t("wa_generate_translations")}
            </button>
          </div>
        </Card>

        {Object.keys(translations).length > 0 && (
          <Card title={<span>{t("wa_preview")} {stale && <span className="text-amber-600 text-xs font-normal">({t("wa_preview_stale")})</span>}</span>}>
            <div className="space-y-3">
              {neededLangs.map(l => (
                <div key={l}>
                  <label className="block text-xs font-medium text-gray-600 mb-1">{langLabel(languages, l)} · {breakdown[l]}</label>
                  <textarea value={translations[l] || ""} onChange={e => setTranslations(tr => ({ ...tr, [l]: e.target.value }))}
                    rows={4} dir={isRtl(l) ? "rtl" : "ltr"} className="w-full px-3 py-2 border rounded-lg text-sm bg-emerald-50/40" />
                </div>
              ))}
            </div>
          </Card>
        )}

        <Card>
          <div className="space-y-3">
            <label className="inline-flex items-center gap-2 text-sm">
              <input type="checkbox" checked={schedule} onChange={e => setSchedule(e.target.checked)} /> {t("wa_schedule_later")}
            </label>
            {schedule && (
              <input type="datetime-local" value={scheduledAt} onChange={e => setScheduledAt(e.target.value)}
                className="w-full px-3 py-2 border rounded-lg text-sm" />
            )}
            {!stale && missingLangs.length > 0 && Object.keys(translations).length > 0 && (
              <p className="text-xs text-amber-700">{t("wa_missing_translations")}</p>
            )}
            <button onClick={send} disabled={!text.trim() || chosen.length === 0 || busy !== "" || (schedule && !scheduledAt)}
              className="btn btn-primary w-full inline-flex items-center justify-center gap-1.5">
              <Send size={15} /> {busy === "send" ? "..." : schedule ? t("wa_schedule_send", { count: chosen.length }) : t("wa_send_to", { count: chosen.length })}
            </button>
          </div>
        </Card>
      </div>
    </div>
  );
}

function Progress({ counts, total }: { counts: Counts; total: number }) {
  const done = counts.sent + counts.delivered + counts.read;
  const pct = (n: number) => `${total ? (n / total) * 100 : 0}%`;
  return (
    <div>
      <div className="h-2 rounded-full bg-gray-100 overflow-hidden flex">
        <div className="bg-emerald-600" style={{ width: pct(counts.read) }} />
        <div className="bg-emerald-400" style={{ width: pct(counts.delivered) }} />
        <div className="bg-sky-400" style={{ width: pct(counts.sent) }} />
        <div className="bg-red-400" style={{ width: pct(counts.failed) }} />
      </div>
      <div className="text-xs text-gray-500 mt-1 tabular-nums">{done}/{total}</div>
    </div>
  );
}

function CountChips({ counts }: { counts: Counts }) {
  const { t } = useTranslation();
  const keys: (keyof Counts)[] = ["queued", "sent", "delivered", "read", "failed", "cancelled"];
  return (
    <div className="flex flex-wrap gap-1.5">
      {keys.filter(k => counts[k] > 0).map(k => (
        <span key={k} className="text-xs text-gray-600">{t(`wa_status_${k}`)}: <b className="tabular-nums">{counts[k]}</b></span>
      ))}
    </div>
  );
}

function BroadcastList({ brandId, onOpen }: { brandId: number; onOpen: (id: number) => void }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<Broadcast[]>([]);
  const load = useCallback(() => {
    apiGet(`/api/whatsapp/broadcasts?brand_id=${brandId}`).then(d => setRows(Array.isArray(d) ? d : [])).catch(() => setRows([]));
  }, [brandId]);
  useEffect(() => { load(); const id = window.setInterval(load, 6000); return () => window.clearInterval(id); }, [load]);
  if (rows.length === 0) return <Card><EmptyState icon={History} title={t("wa_no_broadcasts")} /></Card>;
  return (
    <Card padded={false}>
      <table className="w-full text-sm">
        <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
          <tr>
            <th className="px-4 py-3 text-start">{t("wa_broadcast")}</th>
            <th className="px-4 py-3 text-start">{t("status")}</th>
            <th className="px-4 py-3 text-start w-48">{t("wa_progress")}</th>
            <th className="px-4 py-3 text-start">{t("date")}</th>
          </tr>
        </thead>
        <tbody className="divide-y">
          {rows.map(b => (
            <tr key={b.id} className="hover:bg-gray-50 cursor-pointer" onClick={() => onOpen(b.id)}>
              <td className="px-4 py-3">
                <div className="font-medium truncate max-w-[340px]" dir="auto">{b.title || b.source_text}</div>
                <div className="text-xs text-gray-500">{b.created_by} · {t("wa_recipients_count", { count: b.total })}</div>
              </td>
              <td className="px-4 py-3"><Badge tone={b.status === "completed" ? "green" : b.status === "cancelled" ? "gray" : "blue"}>{t(`wa_bstatus_${b.status}`)}</Badge>
                <div className="mt-1"><CountChips counts={b.counts} /></div></td>
              <td className="px-4 py-3"><Progress counts={b.counts} total={b.total} /></td>
              <td className="px-4 py-3 text-xs text-gray-500">
                {b.scheduled_at && b.status === "scheduled" ? `${t("wa_scheduled_for")} ${fmtTime(b.scheduled_at)}` : fmtTime(b.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function BroadcastDetail({ id, languages, onBack }: { id: number; languages: { code: string; name: string; native: string; rtl: boolean }[]; onBack: () => void }) {
  const { t, i18n } = useTranslation();
  const [b, setB] = useState<Broadcast | null>(null);
  const [statusFilter, setStatusFilter] = useState("");
  const load = useCallback(() => { apiGet(`/api/whatsapp/broadcasts/${id}`).then(setB).catch(() => setB(null)); }, [id]);
  useEffect(() => { load(); const iv = window.setInterval(load, 5000); return () => window.clearInterval(iv); }, [load]);
  if (!b || !b.counts) return <Card><div className="text-sm text-gray-400">...</div></Card>;

  const resend = async () => {
    if (!window.confirm(t("wa_confirm_resend", { count: b.counts.failed }))) return;
    try { const d = await apiJson(`/api/whatsapp/broadcasts/${id}/resend-failed`, "POST", {}); toastSuccess(t("wa_requeued", { count: d.requeued })); load(); }
    catch (e) { toastError((e as Error).message); }
  };
  const cancel = async () => {
    if (!window.confirm(t("wa_confirm_cancel"))) return;
    try { await apiJson(`/api/whatsapp/broadcasts/${id}/cancel`, "POST", {}); load(); }
    catch (e) { toastError((e as Error).message); }
  };
  const msgs = (b.messages || []).filter(m => !statusFilter || m.status === statusFilter);
  return (
    <div className="space-y-5">
      <button onClick={onBack} className="text-sm text-emerald-700 inline-flex items-center gap-1"><ArrowLeft size={14} className="rtl:rotate-180" /> {t("wa_history")}</button>
      <Card title={<span dir="auto">{b.title || t("wa_broadcast")} </span>} actions={<>
        {b.counts.failed > 0 && <button onClick={resend} className="btn btn-secondary inline-flex items-center gap-1.5"><RotateCcw size={14} /> {t("wa_resend_failed")} ({b.counts.failed})</button>}
        {b.counts.queued > 0 && b.status !== "cancelled" && <button onClick={cancel} className="btn btn-secondary inline-flex items-center gap-1.5 text-red-600"><Ban size={14} /> {t("wa_cancel_pending")}</button>}
      </>}>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-sm">
          <div className="md:col-span-2 space-y-2">
            <div className="whitespace-pre-wrap rounded-lg bg-gray-50 p-3" dir="auto">{b.source_text}</div>
            {Object.entries(b.translations).filter(([, v]) => v !== b.source_text).map(([l, v]) => (
              <div key={l} className="rounded-lg bg-emerald-50/50 p-3">
                <div className="text-xs text-gray-500 mb-1">{langLabel(languages, l)}</div>
                <div className="whitespace-pre-wrap" dir={isRtl(l) ? "rtl" : "ltr"}>{v}</div>
              </div>
            ))}
          </div>
          <div className="space-y-2">
            <div><Badge tone={b.status === "completed" ? "green" : "blue"}>{t(`wa_bstatus_${b.status}`)}</Badge></div>
            <Progress counts={b.counts} total={b.total} />
            <CountChips counts={b.counts} />
            <div className="text-xs text-gray-500">{t("wa_sent_by")}: {b.created_by}</div>
            <div className="text-xs text-gray-500">{t("date")}: {fmtTime(b.created_at)}</div>
            {b.scheduled_at && <div className="text-xs text-gray-500">{t("wa_scheduled_for")}: {fmtTime(b.scheduled_at)}</div>}
          </div>
        </div>
      </Card>
      <Card padded={false} title={t("wa_recipients")} actions={
        <select value={statusFilter} onChange={e => setStatusFilter(e.target.value)} className="px-2 py-1 border rounded-md text-sm">
          <option value="">{t("all")}</option>
          {["queued", "sent", "delivered", "read", "failed", "cancelled"].map(s => <option key={s} value={s}>{t(`wa_status_${s}`)}</option>)}
        </select>
      }>
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
            <tr>
              <th className="px-4 py-2.5 text-start">{t("name")}</th>
              <th className="px-4 py-2.5 text-start">{t("phone")}</th>
              <th className="px-4 py-2.5 text-start">{t("wa_language")}</th>
              <th className="px-4 py-2.5 text-start">{t("status")}</th>
              <th className="px-4 py-2.5 text-start">{t("wa_updated")}</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {msgs.map(m => (
              <tr key={m.id}>
                <td className="px-4 py-2" dir="auto">{i18n.language === "ar" ? (m.employee_name_ar || m.employee_name) : m.employee_name}</td>
                <td className="px-4 py-2 text-gray-600" dir="ltr">{m.phone}</td>
                <td className="px-4 py-2">{(m.language || "").toUpperCase()}</td>
                <td className="px-4 py-2"><WaStatusBadge status={m.status} />
                  {m.error && m.status === "failed" && <div className="text-xs text-red-600 mt-0.5 max-w-[320px]">{m.error}</div>}</td>
                <td className="px-4 py-2 text-xs text-gray-500">{fmtTime(m.read_at || m.delivered_at || m.sent_at || m.failed_at || m.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  );
}
