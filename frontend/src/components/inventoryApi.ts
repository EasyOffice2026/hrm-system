import { useEffect, useState } from "react";
import { apiGet } from "../contexts/api";
import { useBrand } from "../contexts/BrandContext";
import { apiJson } from "./whatsappApi";

export const INVENTORY_ROLES = ["owner", "purchasing", "workshop", "viewer"] as const;

export function useInventoryAccess(): boolean {
  const { selectedBrand } = useBrand();
  const brandId = selectedBrand?.id ?? null;
  const [state, setState] = useState<{ brandId: number | null; available: boolean }>({ brandId: null, available: false });
  useEffect(() => {
    if (brandId === null) return;
    let alive = true;
    apiGet(`/api/inventory/status?brand_id=${brandId}`)
      .then((s: { available?: boolean }) => { if (alive) setState({ brandId, available: !!s?.available }); })
      .catch(() => { if (alive) setState({ brandId, available: false }); });
    return () => { alive = false; };
  }, [brandId]);
  return brandId !== null && state.brandId === brandId && state.available;
}

export async function openInventory(brandId: number) {
  const tab = window.open("", "_blank");
  try {
    const { url } = await apiJson("/api/inventory/sso", "POST", { brand_id: brandId });
    if (tab) tab.location.href = url; else window.location.href = url;
  } catch (e) {
    tab?.close();
    throw e;
  }
}
