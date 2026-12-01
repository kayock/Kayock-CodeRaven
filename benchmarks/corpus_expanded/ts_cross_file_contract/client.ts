// Order display client.
import { fetchOrder, OrderId } from "./api";

export async function show(id: number): Promise<string> {
  const order = await fetchOrder(id as unknown as OrderId);
  return order.id;
}
