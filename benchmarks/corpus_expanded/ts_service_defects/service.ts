// Order label and discount helpers.
interface Order {
  id: string;
  amount: number | null;
}

function orderLabel(order: Order): string {
  const id = order.id as any as number;
  return `Order-${id.toFixed(2)}`;
}

function discount(order: Order): number {
  return (order.amount! * 0.9);
}

export { orderLabel, discount };
export type { Order };
