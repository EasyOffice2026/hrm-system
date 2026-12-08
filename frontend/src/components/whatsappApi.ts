import { useEffect, useState } from "react";
import { apiFetch, apiGet } from "../contexts/api";
import { useBrand } from "../contexts/BrandContext";

export interface WaLanguage { code: string; name: string; native: string; rtl: boolean; }
export interface WaStatus { enabled: boolean; can_send: boolean; translation_available: boolean; languages: WaLanguage[]; }
export interface WaMessage {
  id: number; employee_id: number | null; broadcast_id: number | null; employee_name?: string | null;
  employee_name_ar?: string | null; direction: "in" | "out"; phone: string; language: string | null; text: string;
  source_text: string | null; msg_type: string | null; status: string; error: string | null; attempts: number;
  created_at: string | null; scheduled_for: string | null; sent_at: string | null; delivered_at: string | null;
  read_at: string | null; failed_at: string | null;
}

const EMPTY: WaStatus = { enabled: false, can_send: false, translation_available: false, languages: [] };
const RTL = new Set(["ar", "ur"]);
export const isRtl = (lang?: string | null) => RTL.has(lang || "");

export function useWhatsApp(): WaStatus {
  const { selectedBrand } = useBrand();
  const brandId = selectedBrand?.id ?? null;
  const [state, setState] = useState<{ brandId: number | null; status: WaStatus }>({ brandId: null, status: EMPTY });
  useEffect(() => {
    if (brandId === null) return;
    let alive = true;
    apiGet(`/api/whatsapp/status?brand_id=${brandId}`)
      .then((s: WaStatus) => { if (alive) setState({ brandId, status: s?.languages ? s : EMPTY }); })
      .catch(() => { if (alive) setState({ brandId, status: EMPTY }); });
    return () => { alive = false; };
  }, [brandId]);
  return brandId !== null && state.brandId === brandId ? state.status : EMPTY;
}

export async function apiJson(path: string, method: string, body: unknown) {
  const res = await apiFetch(path, {
    method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(typeof data.detail === "string" ? data.detail : "Request failed") as Error & { status?: number };
    err.status = res.status;
    throw err;
  }
  return data;
}

export const langLabel = (languages: WaLanguage[], code: string | null | undefined) => {
  const l = languages.find(x => x.code === code);
  return l ? `${l.name} · ${l.native}` : (code || "");
};

export function fmtTime(iso: string | null | undefined) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

