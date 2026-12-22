import type { PaymentChannel } from "../api/types";

export type PaymentDetails = {
  sender_name: string;
  recipient_name: string;
  amount: string;
  channel: PaymentChannel;
  purpose: string;
};

export const SENDER_ACCOUNT = "FW-DEMO-001";
export const MAX_RUPEES = 100000;

export const EXAMPLES: PaymentDetails[] = [
  { sender_name: "Rahul Kumar", recipient_name: "Meera Nair", amount: "2500", channel: "DEBIT_CARD", purpose: "Course payment" },
  { sender_name: "Priya Sharma", recipient_name: "Arjun Patel", amount: "875", channel: "NET_BANKING", purpose: "Shared expenses" },
  { sender_name: "Dhanush R S", recipient_name: "Ananya Rao", amount: "1000", channel: "UPI", purpose: "Project demonstration" },
];

export const FIRST_DETAILS = EXAMPLES[2];
