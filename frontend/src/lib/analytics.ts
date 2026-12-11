declare global {
  interface Window {
    gtag?: (...args: unknown[]) => void;
    fbq?: (...args: unknown[]) => void;
  }
}

export type AnalyticsItem = {
  item_id: string;
  item_name: string;
  price: number;
  quantity: number;
};

export type PendingPurchase = {
  orderId: string;
  value: number;
  shipping: number;
  coupon?: string | undefined;
  items: AnalyticsItem[];
};

const PENDING_PURCHASE_KEY = "sonrup_pending_purchase";

function callGtag(...args: unknown[]) {
  if (typeof window !== "undefined" && typeof window.gtag === "function") {
    window.gtag(...args);
  }
}

function callFbq(...args: unknown[]) {
  if (typeof window !== "undefined" && typeof window.fbq === "function") {
    window.fbq(...args);
  }
}

export function trackPageView() {
  // GA4 Enhanced Measurement tracks SPA route changes automatically; Meta Pixel needs manual PageView on route transitions.
  callFbq("track", "PageView");
}

export function trackAddToCart(item: AnalyticsItem) {
  const value = item.price * item.quantity;

  callGtag("event", "add_to_cart", {
    currency: "INR",
    value,
    items: [item],
  });

  callFbq("track", "AddToCart", {
    content_ids: [item.item_id],
    content_name: item.item_name,
    content_type: "product",
    value,
    currency: "INR",
  });
}

export function trackBeginCheckout(items: AnalyticsItem[], value: number, coupon?: string) {
  if (items.length === 0) return;

  callGtag("event", "begin_checkout", {
    currency: "INR",
    value,
    ...(coupon ? { coupon } : {}),
    items,
  });

  callFbq("track", "InitiateCheckout", {
    content_ids: items.map((i) => i.item_id),
    contents: items.map((i) => ({ id: i.item_id, quantity: i.quantity })),
    num_items: items.reduce((sum, i) => sum + i.quantity, 0),
    value,
    currency: "INR",
  });
}

export function savePendingPurchase(purchase: PendingPurchase) {
  if (typeof window === "undefined") return;
  try {
    sessionStorage.setItem(PENDING_PURCHASE_KEY, JSON.stringify(purchase));
  } catch {
    /* ignore storage errors */
  }
}

export function flushPendingPurchase(orderId: string) {
  if (typeof window === "undefined") return;
  try {
    const raw = sessionStorage.getItem(PENDING_PURCHASE_KEY);
    if (!raw) return;
    const purchase = JSON.parse(raw) as PendingPurchase;
    if (orderId && purchase.orderId !== orderId) return;
    sessionStorage.removeItem(PENDING_PURCHASE_KEY);

    callGtag("event", "purchase", {
      transaction_id: purchase.orderId,
      currency: "INR",
      value: purchase.value,
      shipping: purchase.shipping,
      ...(purchase.coupon ? { coupon: purchase.coupon } : {}),
      items: purchase.items,
    });

    callFbq("track", "Purchase", {
      content_ids: purchase.items.map((i) => i.item_id),
      contents: purchase.items.map((i) => ({ id: i.item_id, quantity: i.quantity })),
      content_type: "product",
      num_items: purchase.items.reduce((sum, i) => sum + i.quantity, 0),
      value: purchase.value,
      currency: "INR",
    });
  } catch {
    /* ignore */
  }
}
