import { useEffect, useState } from "react";
import { apiGet, apiPost } from "./api";

type Status = {
  download_state: string;
  download_speed_text: string;
  throttle: { cooling_down: boolean; cooldown_remaining: number; speed_limited: boolean };
  task_counts: Record<string, number>;
  max_download_task: number | null;
};

type TaskItem = {
  id: number;
  task_key: string | null;
  task_type: string;
  chat_id: number;
  status: string;
  created_at: string | null;
};

type HistoryItem = {
  id: number;
  chat_id: number;
  message_id: number;
  file_name: string | null;
  status: string;
  created_at: string | null;
};

export default function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [concurrency, setConcurrency] = useState(5);
  const [error, setError] = useState("");

  const refresh = async () => {
    try {
      const [s, t, h] = await Promise.all([
        apiGet<Status>("/api/status"),
        apiGet<{ items: TaskItem[] }>("/api/tasks?limit=50"),
        apiGet<{ items: HistoryItem[] }>("/api/history?limit=50"),
      ]);
      setStatus(s);
      setTasks(t.items);
      setHistory(h.items);
      if (s.max_download_task) setConcurrency(s.max_download_task);
      setError("");
    } catch (e) {
      setError(String(e));
    }
  };

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 5000);
    return () => clearInterval(timer);
  }, []);

  const updateConcurrency = async (value: number) => {
    setConcurrency(value);
    await apiPost("/api/concurrency", { value });
    await refresh();
  };

  return (
    <main style={{ fontFamily: "system-ui", padding: 24, maxWidth: 1100, margin: "0 auto" }}>
      <h1>Telegram Media Downloader</h1>
      {error && <p style={{ color: "crimson" }}>{error}</p>}
      {status && (
        <section>
          <p>状态：{status.download_state} ｜ 速度：{status.download_speed_text}</p>
          {status.throttle.cooling_down && (
            <p style={{ color: "orange" }}>
              冷却中：剩余 {status.throttle.cooldown_remaining}s
            </p>
          )}
          {status.throttle.speed_limited && (
            <p style={{ color: "orange" }}>检测到静默限速</p>
          )}
          <p>任务计数：{JSON.stringify(status.task_counts)}</p>
          <label>
            并发数：
            <select
              value={concurrency}
              onChange={(e) => updateConcurrency(Number(e.target.value))}
            >
              {[1, 2, 3, 4, 5, 6].map((n) => (
                <option key={n} value={n}>{n}</option>
              ))}
            </select>
          </label>
        </section>
      )}

      <h2>任务</h2>
      <table width="100%" border={1} cellPadding={6}>
        <thead>
          <tr><th>ID</th><th>类型</th><th>频道</th><th>状态</th><th>创建时间</th></tr>
        </thead>
        <tbody>
          {tasks.map((t) => (
            <tr key={t.id}>
              <td>{t.task_key ?? t.id}</td>
              <td>{t.task_type}</td>
              <td>{t.chat_id}</td>
              <td>{t.status}</td>
              <td>{t.created_at}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2>下载历史</h2>
      <table width="100%" border={1} cellPadding={6}>
        <thead>
          <tr><th>频道</th><th>消息</th><th>文件</th><th>状态</th><th>时间</th></tr>
        </thead>
        <tbody>
          {history.map((h) => (
            <tr key={h.id}>
              <td>{h.chat_id}</td>
              <td>{h.message_id}</td>
              <td>{h.file_name}</td>
              <td>{h.status}</td>
              <td>{h.created_at}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </main>
  );
}
