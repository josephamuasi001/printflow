import { useEffect, useState } from "react";

import { ApiError } from "../../../api/client";
import { getCurrentPriceList, type PriceList, type ServiceRecord } from "../../../api/pricing";
import { FormError, type ErrorView } from "../../../components/Form";
import type { Explain } from "./PricingPage";
import { PriceListView } from "./PriceListView";

interface Props {
  services: ServiceRecord[];
  canManage: boolean;
  explain: Explain;
}

/** The price list in force now (read-only for everyone). */
export function CurrentPrices({ services, canManage, explain }: Props) {
  // undefined = loading; null = nothing published yet.
  const [current, setCurrent] = useState<PriceList | null | undefined>(undefined);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    let active = true;
    getCurrentPriceList().then(
      (result) => active && setCurrent(result),
      (caught: unknown) => {
        if (!active) return;
        if (caught instanceof ApiError && caught.code === "no_published_price_list") setCurrent(null);
        else setError(explain(caught));
      },
    );
    return () => {
      active = false;
    };
  }, [explain]);

  if (error) return <FormError error={error} />;
  if (current === undefined) {
    return (
      <p className="muted" role="status">
        Loading prices…
      </p>
    );
  }
  if (current === null) {
    return (
      <p className="muted" role="status">
        No price list has been published yet.
        {canManage ? " Prepare one in the Draft price list tab." : " Ask the Owner/Admin to publish the prices."}
      </p>
    );
  }
  return <PriceListView priceList={current} services={services} badge="Current" />;
}
