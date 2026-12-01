// Order API access.
export type OrderId = string;

export interface Order {
  id: OrderId;
}

export async function fetchOrder(id: OrderId): Promise<Order> {
  const resp = await fetch(`/api/orders/${encodeURIComponent(id)}`);
  return resp.json();
}
