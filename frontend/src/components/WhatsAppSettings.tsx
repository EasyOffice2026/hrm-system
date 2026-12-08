import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { MessageCircle, PlugZap, Check } from "lucide-react";
import { apiGet } from "../contexts/api";
import { Badge } from "./ui";
import { toastError, toastSuccess } from "./toastStore";
import { apiJson } from "./whatsappApi";

interface TemplateRef { id: string; lang: string; }
interface CompanyWa {
  brand_id: number; brand_name: string; brand_name_ar: string; enabled: boolean; has_api_key: boolean;
  api_key_hint: string; templates: Record<string, TemplateRef>; webhook_connected: boolean;
}
interface ZokoTemplate { id: string; lang: string; type: string; variables: number; text: string; }

const TEMPLATE_LANGS = [{ code: "en", label: "English" }, { code: "ar", label: "Arabic" }];

export default function WhatsAppSettings() {
  const { t, i18n } = useTranslation();
  const [rows, setRows] = useState<CompanyWa[]>([]);
  const [editing, setEditing] = useState<number | null>(null);
  const load = useCallback(() => {
    apiGet("/api/whatsapp/settings").then(d => setRows(Array.isArray(d) ? d : [])).catch(() => setRows([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const toggle = async (r: CompanyWa) => {
    try {
      await apiJson(`/api/whatsapp/settings/${r.brand_id}`, "PUT", { enabled: !r.enabled });
      toastSuccess(t("wa_saved"));
      load();
    } catch (e) { toastError((e as Error).message); setEditing(r.brand_id); }
  };

  return (
    <div className="card p-5 max-w-4xl mb-6">
      <div className="flex items-center gap-2 mb-1">
        <MessageCircle size={18} className="text-emerald-700" />
        <h3 className="text-lg font-semibold">{t("wa_settings")}</h3>
      </div>
      <p className="text-sm text-gray-500 mb-4">{t("wa_settings_hint")}</p>
      <div className="divide-y border rounded-lg">
        {rows.map(r => (
          <div key={r.brand_id} className="p-3">
            <div className="flex flex-wrap items-center gap-3">
              <div className="flex-1 min-w-[160px] font-medium">{i18n.language === "ar" ? (r.brand_name_ar || r.brand_name) : r.brand_name}</div>
              <Badge tone={r.enabled ? "green" : "gray"} dot>{r.enabled ? t("wa_enabled") : t("wa_disabled")}</Badge>
              {r.enabled && <Badge tone={r.webhook_connected ? "green" : "amber"}>{t("wa_webhook")}: {r.webhook_connected ? t("wa_webhook_connected") : "—"}</Badge>}
              <button onClick={() => setEditing(editing === r.brand_id ? null : r.brand_id)} className="btn btn-secondary">{t("wa_configure")}</button>
              <button onClick={() => toggle(r)} className={`btn ${r.enabled ? "btn-secondary text-red-600" : "btn-primary"}`}>
                {r.enabled ? t("wa_deactivate") : t("wa_activate")}
              </button>
            </div>
            {editing === r.brand_id && <CompanyConfig row={r} onSaved={() => { load(); }} />}
          </div>
        ))}
      </div>
    </div>
  );
}

function CompanyConfig({ row, onSaved }: { row: CompanyWa; onSaved: () => void }) {
  const { t } = useTranslation();
  const [apiKey, setApiKey] = useState("");
  const [templates, setTemplates] = useState<Record<string, TemplateRef>>(row.templates || {});
  const [available, setAvailable] = useState<ZokoTemplate[]>([]);
  const [busy, setBusy] = useState("");

  const loadTemplates = async () => {
    setBusy("test");
    try {
      const d = await apiJson(`/api/whatsapp/settings/${row.brand_id}/test`, "POST", {});
      const list: ZokoTemplate[] = (d.templates || []).filter((x: ZokoTemplate) => x.variables === 1);
      setAvailable(list);
      toastSuccess(t("wa_templates_loaded", { count: list.length }));
    } catch (e) { toastError((e as Error).message); }
    setBusy("");
  };

  const save = async () => {
    setBusy("save");
    try {
      await apiJson(`/api/whatsapp/settings/${row.brand_id}`, "PUT", { ...(apiKey ? { api_key: apiKey } : {}), templates });
      setApiKey("");
      toastSuccess(t("wa_saved"));
      onSaved();
    } catch (e) { toastError((e as Error).message); }
    setBusy("");
  };

  const connect = async () => {
    setBusy("webhook");
    try {
      await apiJson(`/api/whatsapp/settings/${row.brand_id}/webhook`, "POST", {});
      toastSuccess(t("wa_webhook_connected"));
      onSaved();
    } catch (e) { toastError((e as Error).message); }
    setBusy("");
  };

  const options = (lang: string) => {
    const list = available.filter(a => a.lang === lang || a.lang.startsWith(`${lang}_`));
    const cur = templates[lang];
    if (cur && !list.find(a => a.id === cur.id)) list.unshift({ id: cur.id, lang: cur.lang, type: "", variables: 1, text: "" });
    return list;
  };

  return (
    <div className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-4 bg-gray-50 rounded-lg p-4">
      <div>
        <label className="block text-sm font-medium mb-1">
          Zoko {t("wa_api_key")} {row.has_api_key && <span className="text-green-600 text-xs">({t("wa_key_saved")} {row.api_key_hint})</span>}
        </label>
        <input type="password" value={apiKey} onChange={e => setApiKey(e.target.value)} autoComplete="new-password"
          placeholder={row.has_api_key ? t("wa_leave_blank_keep") : ""} className="w-full px-3 py-2 border rounded-lg text-sm bg-white" />
        <div className="flex flex-wrap gap-2 mt-3">
          <button onClick={save} disabled={busy !== ""} className="btn btn-primary inline-flex items-center gap-1.5"><Check size={14} /> {t("save")}</button>
          <button onClick={loadTemplates} disabled={busy !== "" || !row.has_api_key} className="btn btn-secondary">{busy === "test" ? "..." : t("wa_test_connection")}</button>
          <button onClick={connect} disabled={busy !== "" || !row.has_api_key} className="btn btn-secondary inline-flex items-center gap-1.5">
            <PlugZap size={14} /> {row.webhook_connected ? t("wa_webhook_connected") : `${t("wa_webhook")}: ${t("wa_webhook_connect")}`}
          </button>
        </div>
      </div>
      <div>
        <div className="text-sm font-medium mb-1">{t("wa_templates")}</div>
        {TEMPLATE_LANGS.map(l => (
          <div key={l.code} className="mb-2">
            <label className="block text-xs text-gray-600 mb-0.5">{t("wa_template_for", { lang: l.label })}</label>
            <select value={templates[l.code]?.id || ""} className="w-full px-3 py-2 border rounded-lg text-sm bg-white"
              onChange={e => {
                const tpl = options(l.code).find(o => o.id === e.target.value);
                setTemplates(cur => {
                  const next = { ...cur };
                  if (tpl) next[l.code] = { id: tpl.id, lang: tpl.lang }; else delete next[l.code];
                  return next;
                });
              }}>
              <option value="">{t("wa_template_none")}</option>
              {options(l.code).map(o => <option key={`${o.id}-${o.lang}`} value={o.id}>{o.id}{o.text ? ` — ${o.text.slice(0, 60)}` : ""}</option>)}
            </select>
          </div>
        ))}
        <p className="text-xs text-gray-500">{t("wa_template_fallback")}</p>
      </div>
    </div>
  );
}
