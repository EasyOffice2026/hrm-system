import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Boxes } from "lucide-react";
import { apiGet } from "../contexts/api";
import { Badge } from "./ui";
import { toastError, toastSuccess } from "./toastStore";
import { apiJson } from "./whatsappApi";

interface CompanyInventory { brand_id: number; brand_name: string; brand_name_ar: string | null; enabled: boolean; }

export default function InventorySettings() {
  const { t, i18n } = useTranslation();
  const [rows, setRows] = useState<CompanyInventory[]>([]);
  const load = useCallback(() => {
    apiGet("/api/inventory/settings").then(d => setRows(Array.isArray(d) ? d : [])).catch(() => setRows([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const toggle = async (r: CompanyInventory) => {
    try {
      await apiJson(`/api/inventory/settings/${r.brand_id}`, "PUT", { enabled: !r.enabled });
      toastSuccess(t("inv_saved"));
      load();
    } catch (e) { toastError((e as Error).message); }
  };

  return (
    <div className="card p-5 max-w-4xl mb-6">
      <div className="flex items-center gap-2 mb-1">
        <Boxes size={18} className="text-emerald-700" />
        <h3 className="text-lg font-semibold">{t("inv_settings")}</h3>
      </div>
      <p className="text-sm text-gray-500 mb-4">{t("inv_settings_hint")}</p>
      <div className="divide-y border rounded-lg">
        {rows.map(r => (
          <div key={r.brand_id} className="p-3 flex flex-wrap items-center gap-3">
            <div className="flex-1 min-w-[160px] font-medium">{i18n.language === "ar" ? (r.brand_name_ar || r.brand_name) : r.brand_name}</div>
            <Badge tone={r.enabled ? "green" : "gray"} dot>{r.enabled ? t("wa_enabled") : t("wa_disabled")}</Badge>
            <button onClick={() => toggle(r)} className={`btn ${r.enabled ? "btn-secondary text-red-600" : "btn-primary"}`}>
              {r.enabled ? t("wa_deactivate") : t("wa_activate")}
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
