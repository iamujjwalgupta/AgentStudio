import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type NotifyChannel = "email" | "slack";
export type NotifyEvent = { id: string; label: string; to: string; channels: NotifyChannel[] };
export type Delivery = {
  id: string;
  event: string;
  label: string;
  channel: NotifyChannel;
  recipient: string;
  subject: string;
  status: "sent" | "failed" | "skipped";
  detail: string;
  at: string;
};
export type Notifications = { events: NotifyEvent[]; available: Record<NotifyChannel, boolean>; recent: Delivery[] };

const KEY = ["notifications"];

export function useNotifications(enabled: boolean) {
  return useQuery({ queryKey: KEY, queryFn: () => api<Notifications>("/workspace/notifications"), enabled });
}

export function useSetNotification() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (choice: { event: string; channels: NotifyChannel[] }) =>
      api<Notifications>("/workspace/notifications", { method: "PUT", body: JSON.stringify(choice) }),
    onSuccess: (page) => client.setQueryData(KEY, page),
  });
}
