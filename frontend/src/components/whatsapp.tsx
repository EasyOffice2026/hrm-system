import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { MessageCircle, X, Languages, Send, Check, CheckCheck, Clock, AlertCircle } from "lucide-react";
import { apiGet } from "../contexts/api";
import { apiJson, fmtTime, isRtl, langLabel, type WaMessage, type WaStatus } from "./whatsappApi";
import { useBrand } from "../contexts/BrandContext";
import { toastError, toastSuccess } from "./toastStore";

const STATUS_STYLE: Record<string, string> = {
  queued: "bg-gray-100 text-gray-600", sending: "bg-blue-50 text-blue-700", sent: "bg-sky-50 text-sky-700",
  delivered: "bg-emerald-50 text-emerald-700", read: "bg-emerald-100 text-emerald-800",
  failed: "bg-red-50 text-red-700", cancelled: "bg-gray-100 text-gray-500", received: "bg-amber-50 text-amber-700",
};

export function WaStatusBadge({ status }: { status: string }) {
  const { t } = useTranslation();
  const Icon = status === "read" || status === "delivered" ? CheckCheck : status === "sent" ? Check
    : status === "failed" ? AlertCircle : Clock;
  return (
    <span className={`badge ${STATUS_STYLE[status] || STATUS_STYLE.queued}`}>
      <Icon size={12} /> {t(`wa_status_${status}`)}
    </span>
  );
}

interface EmployeeLite { id: number; name: string; name_ar: string; }

export function WhatsAppComposeModal({ employee, status, onClose }: {
  employee: EmployeeLite; status: WaStatus; onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { selectedBrand } = useBrand();
  const [history, setHistory] = useState<WaMessage[]>([]);
  const [inWindow, setInWindow] = useState(false);
  const [phone, setPhone] = useState("");
  const [language, setLanguage] = useState("en");
  const [text, setText] = useState("");
  const [translated, setTranslated] = useState("");
  const [translatedFor, setTranslatedFor] = useState("");
  const [busy, setBusy] = useState<"" | "translate" | "send">("");

  const load = useCallback(async () => {
    try {
      const d = await apiGet(`/api/whatsapp/messages?employee_id=${employee.id}`);
      if (d?.messages) {
        setHistory(d.messages); setInWindow(d.in_window); setPhone(d.phone);
        setLanguage(prev => (prev === "en" && d.language ? d.language : prev));
      }
    } catch { /* ignore */ }
  }, [employee.id]);

  useEffect(() => { load(); const id = window.setInterval(load, 8000); return () => window.clearInterval(id); }, [load]);

  const stale = translatedFor !== `${language}::${text.trim()}`;
  const translate = async () => {
    if (!text.trim()) return;
    setBusy("translate");
    try {
      const d = await apiJson("/api/whatsapp/translate-preview", "POST",
        { brand_id: selectedBrand?.id, text, languages: [language] });
      setTranslated(d.translations?.[language] || text);
      setTranslatedFor(`${language}::${text.trim()}`);
    } catch (e) { toastError((e as Error).message); }
    setBusy("");
  };

  const send = async () => {
    if (!text.trim()) return;
    const useTranslated = translated.trim() && !stale;
    if (!window.confirm(t("wa_confirm_send_one", { name: employee.name }))) return;
    setBusy("send");
    try {
      await apiJson("/api/whatsapp/send", "POST", {
        employee_id: employee.id, text, language, translated_text: useTranslated ? translated : (language === "en" ? text : ""),
      });
      toastSuccess(t("wa_queued"));
      setText(""); setTranslated(""); setTranslatedFor("");
      load();
    } catch (e) { toastError((e as Error).message); }
    setBusy("");
  };

  const name = i18n.language === "ar" ? (employee.name_ar || employee.name) : employee.name;
  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-xl shadow-xl w-full max-w-2xl max-h-[92vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between px-5 py-3.5 border-b">
          <div className="flex items-center gap-2 min-w-0">
            <span className="w-8 h-8 rounded-full bg-emerald-50 text-emerald-700 flex items-center justify-center"><MessageCircle size={16} /></span>
            <div className="min-w-0">
              <div className="font-semibold truncate" dir="auto">{name}</div>
              <div className="text-xs text-gray-500" dir="ltr">{phone || t("wa_no_number")}</div>
            </div>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-md text-gray-500 hover:bg-gray-100"><X size={18} /></button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-3 bg-gray-50 space-y-2 min-h-[120px]">
          {history.length === 0 && <div className="text-sm text-gray-400 text-center py-6">{t("wa_no_messages")}</div>}
          {history.map(m => (
            <div key={m.id} className={`flex ${m.direction === "out" ? "justify-end" : "justify-start"}`}>
              <div className={`max-w-[80%] rounded-lg px-3 py-2 text-sm shadow-sm ${m.direction === "out" ? "bg-emerald-50" : "bg-white"}`}>
                <div className="whitespace-pre-wrap" dir={isRtl(m.language) ? "rtl" : "auto"}>{m.text}</div>
                <div className="flex items-center gap-2 justify-end mt-1 text-[11px] text-gray-400">
                  <span>{fmtTime(m.sent_at || m.created_at)}</span>
                  {m.direction === "out" && <WaStatusBadge status={m.status} />}
                </div>
                {m.error && m.status === "failed" && <div className="text-[11px] text-red-600 mt-1">{m.error}</div>}
              </div>
            </div>
          ))}
        </div>

        <div className="p-5 border-t space-y-3">
          <div className={`text-xs rounded-md px-3 py-2 ${inWindow ? "bg-emerald-50 text-emerald-800" : "bg-amber-50 text-amber-800"}`}>
            {inWindow ? t("wa_window_open") : t("wa_window_closed")}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="sm:col-span-2">
              <label className="block text-sm font-medium mb-1">{t("wa_message")}</label>
              <textarea value={text} onChange={e => setText(e.target.value)} rows={4} maxLength={4000}
                placeholder={t("wa_message_placeholder")} className="w-full px-3 py-2 border rounded-lg text-sm" dir="auto" />
            </div>
            <div>
              <label className="block text-sm font-medium mb-1">{t("wa_language")}</label>
              <select value={language} onChange={e => setLanguage(e.target.value)} className="w-full px-3 py-2 border rounded-lg text-sm">
                {status.languages.map(l => <option key={l.code} value={l.code}>{l.name} · {l.native}</option>)}
              </select>
              <button type="button" onClick={translate} disabled={!text.trim() || busy !== "" || !status.translation_available}
                className="btn btn-secondary w-full mt-2 inline-flex items-center justify-center gap-1.5">
                <Languages size={15} /> {busy === "translate" ? "..." : t("wa_translate_preview")}
              </button>
            </div>
          </div>
          {translated && (
            <div>
              <label className="block text-sm font-medium mb-1">
                {t("wa_preview")} — {langLabel(status.languages, language)} {stale && <span className="text-amber-600 text-xs">({t("wa_preview_stale")})</span>}
              </label>
              <textarea value={translated} onChange={e => setTranslated(e.target.value)} rows={4}
                className="w-full px-3 py-2 border rounded-lg text-sm bg-emerald-50/40" dir={isRtl(language) ? "rtl" : "ltr"} />
            </div>
          )}
          <div className="flex items-center justify-between gap-3">
            <p className="text-xs text-gray-500">{t("wa_placeholders_hint")}</p>
            <button type="button" onClick={send} disabled={!text.trim() || busy !== "" || !phone}
              className="btn btn-primary inline-flex items-center gap-1.5">
              <Send size={15} /> {busy === "send" ? "..." : t("wa_send")}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
