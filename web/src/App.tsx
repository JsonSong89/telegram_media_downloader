import { useCallback, useEffect, useRef, useState } from "react";
import { apiDelete, apiGet, apiPatch, apiPost } from "./api";

type TabKey =
  | "overview"
  | "downloads"
  | "tasks"
  | "history"
  | "packages"
  | "keywords"
  | "config";

type Throttle = {
  cooling_down: boolean;
  cooldown_remaining: number;
  speed_limited: boolean;
};

type Status = {
  download_state: string;
  download_speed: number;
  download_speed_text: string;
  throttle: Throttle;
  task_counts: Record<string, number>;
  max_download_task: number | null;
};

type DownloadItem = {
  chat_id: number;
  message_id: number;
  file_name: string | null;
  total_size: number;
  down_byte: number;
  progress: number;
  download_speed: number;
  status: string;
  task_id: string | null;
  start_time: number | null;
};

type TaskItem = {
  id: number;
  task_key: string | null;
  task_type: string;
  chat_id: number;
  status: string;
  message_id: number | null;
  total_count: number | null;
  success_count: number | null;
  failed_count: number | null;
  skipped_count: number | null;
  error: string | null;
  payload?: Record<string, unknown> | null;
  error_type: string | null;
  retry_count: number | null;
  next_retry_at: string | null;
  created_at: string | null;
  updated_at: string | null;
};

type HistoryItem = {
  id: number;
  chat_id: number;
  message_id: number;
  file_unique_id: string | null;
  file_name: string | null;
  media_type: string | null;
  file_size: number | null;
  status: string;
  error: string | null;
  task_id: string | null;
  created_at: string | null;
};

type PackageItem = {
  id: number;
  chat_id: number;
  anchor_message_id: number | null;
  package_type: string;
  title: string | null;
  total_items: number | null;
  total_size: number | null;
  status: string;
  updated_at: string | null;
};

type PackageRow = {
  id: number;
  package_id: number;
  chat_id: number;
  message_id: number;
  file_unique_id: string | null;
  file_name: string | null;
  media_type: string | null;
  file_size: number | null;
  downloaded: boolean;
  message_date: string | null;
  created_at: string | null;
};

type KeywordRule = {
  id: number;
  group_name: string;
  required_keywords: string[];
  include_keywords: string[];
  exclude_keywords: string[];
  enabled: boolean;
};

const EXCLUDE_TYPE_OPTIONS: { key: string; label: string }[] = [
  { key: "image", label: "图片" },
  { key: "archive", label: "压缩包" },
  { key: "audio", label: "音频" },
  { key: "animation", label: "动画" },
  { key: "document", label: "文档" },
];

const TYPE_FILTER_OPTIONS: { key: string; label: string }[] = [
  { key: "", label: "全部类型" },
  { key: "video", label: "只看视频" },
  { key: "image", label: "只看图片" },
  { key: "audio", label: "只看音频" },
  { key: "document", label: "只看文档" },
  { key: "archive", label: "只看压缩包" },
  { key: "animation", label: "只看动画" },
  { key: "other", label: "只看其他" },
];

const TYPE_LABELS: Record<string, string> = Object.fromEntries(
  [...TYPE_FILTER_OPTIONS, ...EXCLUDE_TYPE_OPTIONS].map((item) => [
    item.key,
    item.label.replace(/^只看/, ""),
  ]),
);

const TABS: { key: TabKey; label: string }[] = [
  { key: "overview", label: "概览" },
  { key: "downloads", label: "下载" },
  { key: "tasks", label: "任务" },
  { key: "history", label: "历史" },
  { key: "packages", label: "资源包" },
  { key: "keywords", label: "关键词规则" },
  { key: "config", label: "配置" },
];

const STATUS_LABELS: Record<string, string> = {
  downloading: "下载中",
  success: "成功",
  failed: "失败",
  skipped: "已跳过",
  running: "进行中",
  pending: "等待中",
  interrupted: "已中断",
  completed: "已完成",
  error: "错误",
  paused: "已暂停",
};

function formatBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value.toFixed(idx === 0 ? 0 : 2)} ${units[idx]}`;
}

function formatSpeed(bytes: number | null | undefined): string {
  return `${formatBytes(bytes)}/s`;
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

function formatTime(value: string | null | undefined): string {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function StatusBadge({ status }: { status: string }) {
  return <span className={`badge ${status}`}>{statusLabel(status)}</span>;
}

function ProgressBar({ value }: { value: number }) {
  const clamped = Math.max(0, Math.min(100, value));
  return (
    <div className="progress" title={`${clamped}%`}>
      <div className="progress-bar" style={{ width: `${clamped}%` }} />
    </div>
  );
}

export default function App() {
  const [tab, setTab] = useState<TabKey>("overview");
  const [status, setStatus] = useState<Status | null>(null);
  const [downloads, setDownloads] = useState<DownloadItem[]>([]);
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [failedTasks, setFailedTasks] = useState<TaskItem[]>([]);
  const [failedTotal, setFailedTotal] = useState(0);
  const [selectedFailedKeys, setSelectedFailedKeys] = useState<string[]>([]);
  const [failedLoading, setFailedLoading] = useState(false);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [packages, setPackages] = useState<PackageItem[]>([]);
  const [packageItems, setPackageItems] = useState<PackageRow[]>([]);
  const [selectedPackage, setSelectedPackage] = useState<PackageItem | null>(null);
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);
  const [detailTitle, setDetailTitle] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  const [rules, setRules] = useState<KeywordRule[]>([]);
  const [config, setConfig] = useState<Record<string, unknown> | null>(null);
  const [concurrency, setConcurrency] = useState<number>(3);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [downloadFilter, setDownloadFilter] = useState<string>("all");
  const [taskStatusFilter, setTaskStatusFilter] = useState<string>("");
  const [taskChatFilter, setTaskChatFilter] = useState<string>("");
  const [historyStatusFilter, setHistoryStatusFilter] = useState<string>("");
  const [historyChatFilter, setHistoryChatFilter] = useState<string>("");

  const [scanChatId, setScanChatId] = useState("");
  const [scanLimit, setScanLimit] = useState("0");
  const [scanMinId, setScanMinId] = useState("");
  const [scanMaxId, setScanMaxId] = useState("");
  const [scanStartDate, setScanStartDate] = useState("");
  const [scanEndDate, setScanEndDate] = useState("");
  const [scanTitle, setScanTitle] = useState("");
  const [scanType, setScanType] = useState("channel");
  const [scanIncremental, setScanIncremental] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [itemCursors, setItemCursors] = useState<(number | null)[]>([null]);
  const [itemTotal, setItemTotal] = useState(0);
  const [itemHasMore, setItemHasMore] = useState(false);
  const [itemNextCursor, setItemNextCursor] = useState<number | null>(null);
  const [itemOrder, setItemOrder] = useState<"asc" | "desc">("asc");
  const [itemKeyword, setItemKeyword] = useState("");
  const [itemKeywordInput, setItemKeywordInput] = useState("");
  const [itemTypeFilter, setItemTypeFilter] = useState("");
  const [itemExcludeTypes, setItemExcludeTypes] = useState<string[]>([]);
  const [editPackage, setEditPackage] = useState<PackageItem | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editType, setEditType] = useState("channel");
  const [pruneTarget, setPruneTarget] = useState<PackageItem | null>(null);
  const [pruneKeepLast, setPruneKeepLast] = useState("");
  const [pruneMinId, setPruneMinId] = useState("");
  const backfillRetriesRef = useRef(0);

  const [ruleGroup, setRuleGroup] = useState("");
  const [ruleRequired, setRuleRequired] = useState("");
  const [ruleInclude, setRuleInclude] = useState("");
  const [ruleExclude, setRuleExclude] = useState("");
  const [ruleEnabled, setRuleEnabled] = useState(true);

  const refreshLive = useCallback(async () => {
    try {
      const [s, d] = await Promise.all([
        apiGet<Status>("/api/status"),
        apiGet<{ items: DownloadItem[] }>("/api/downloads"),
      ]);
      setStatus(s);
      setDownloads(d.items);
      if (s.max_download_task) setConcurrency(s.max_download_task);
      setError("");
    } catch (e) {
      setError(String(e));
    }
  }, []);

  const refreshTasks = useCallback(async () => {
    const params = new URLSearchParams({ limit: "100" });
    if (taskStatusFilter) params.set("status", taskStatusFilter);
    if (taskChatFilter.trim()) params.set("chat_id", taskChatFilter.trim());
    try {
      const res = await apiGet<{ items: TaskItem[] }>(`/api/tasks?${params}`);
      setTasks(res.items);
    } catch (e) {
      setError(String(e));
    }
  }, [taskStatusFilter, taskChatFilter]);

  const loadFailedTasks = useCallback(async () => {
    setFailedLoading(true);
    try {
      const res = await apiGet<{ items: TaskItem[]; total?: number }>(
        "/api/tasks?status=failed&task_type=download_message&limit=500",
      );
      const items = res.items.filter((t) => t.task_type === "download_message");
      setFailedTasks(items);
      setFailedTotal(res.total ?? items.length);
      setSelectedFailedKeys((prev) =>
        prev.filter((key) => items.some((t) => t.task_key === key)),
      );
      setError("");
    } catch (e) {
      setError(String(e));
    } finally {
      setFailedLoading(false);
    }
  }, []);

  const retryFailedTasks = async (retryAll: boolean) => {
    setNotice("");
    setError("");
    if (!retryAll && selectedFailedKeys.length === 0) {
      setError("请先选择要恢复的失败任务");
      return;
    }
    try {
      const res = await apiPost<{
        requeued: number;
        task_keys?: string[];
        error?: string;
      }>(
        "/api/tasks/retry-failed",
        retryAll ? { all: true } : { task_keys: selectedFailedKeys },
      );
      if (res.error) {
        setError(res.error);
        return;
      }
      setNotice(
        `已重新排队 ${res.requeued} 个失败任务；恢复后优先断点续传，校验异常会自动从头重下`,
      );
      setSelectedFailedKeys([]);
      await Promise.all([loadFailedTasks(), refreshTasks(), refreshLive()]);
    } catch (e) {
      setError(String(e));
    }
  };

  const retryTaskNow = async (taskKey: string) => {
    setNotice("");
    setError("");
    try {
      const res = await apiPost<{
        requeued: number;
        task_keys?: string[];
        error?: string;
      }>("/api/tasks/retry-now", { task_keys: [taskKey] });
      if (res.error) {
        setError(res.error);
        return;
      }
      setNotice(`已立即重试 ${res.requeued} 个任务`);
      await Promise.all([refreshTasks(), loadFailedTasks(), refreshLive()]);
    } catch (e) {
      setError(String(e));
    }
  };

  const setTaskPaused = async (taskKey: string, paused: boolean) => {
    setNotice("");
    setError("");
    try {
      const res = await apiPost<{
        paused?: number;
        resumed?: number;
        error?: string;
      }>(paused ? "/api/tasks/pause" : "/api/tasks/resume", {
        task_keys: [taskKey],
      });
      if (res.error) {
        setError(res.error);
        return;
      }
      setNotice(paused ? `已暂停任务 ${taskKey}` : `已继续任务 ${taskKey}`);
      await Promise.all([refreshTasks(), refreshLive()]);
    } catch (e) {
      setError(String(e));
    }
  };

  const setAllTasksPaused = async (paused: boolean) => {
    setNotice("");
    setError("");
    try {
      const res = await apiPost<{
        paused?: number;
        resumed?: number;
        error?: string;
      }>(paused ? "/api/tasks/pause" : "/api/tasks/resume", {
        all: true,
      });
      if (res.error) {
        setError(res.error);
        return;
      }
      setNotice(
        paused
          ? `已暂停 ${res.paused ?? 0} 个任务`
          : `已继续 ${res.resumed ?? 0} 个任务`,
      );
      await Promise.all([refreshTasks(), refreshLive()]);
    } catch (e) {
      setError(String(e));
    }
  };

  const openTaskDetail = async (task: TaskItem) => {
    if (!task.task_key) return;
    setDetailTitle(`任务 ${task.task_key} 详情`);
    setDetail(null);
    setDetailLoading(true);
    try {
      const res = await apiGet<Record<string, unknown>>(
        `/api/tasks/detail?task_key=${encodeURIComponent(task.task_key)}`,
      );
      setDetail(res);
    } catch (e) {
      setError(String(e));
    } finally {
      setDetailLoading(false);
    }
  };

  const cleanupTempFiles = async () => {
    setNotice("");
    setError("");
    try {
      const res = await apiPost<{
        deleted: number;
        bytes: number;
        skipped: number;
        error?: string;
      }>("/api/maintenance/cleanup-temp", { max_age_days: 1 });
      if (res.error) {
        setError(res.error);
      } else {
        setNotice(
          `已清理 ${res.deleted} 个过期临时文件，释放 ${formatBytes(res.bytes)}（跳过 ${res.skipped} 个近期文件）`,
        );
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const refreshHistory = useCallback(async () => {
    const params = new URLSearchParams({ limit: "100" });
    if (historyStatusFilter) params.set("status", historyStatusFilter);
    if (historyChatFilter.trim()) params.set("chat_id", historyChatFilter.trim());
    try {
      const res = await apiGet<{ items: HistoryItem[] }>(`/api/history?${params}`);
      setHistory(res.items);
    } catch (e) {
      setError(String(e));
    }
  }, [historyStatusFilter, historyChatFilter]);

  const refreshPackages = useCallback(async () => {
    try {
      const res = await apiGet<{ items: PackageItem[] }>("/api/packages?limit=200");
      setPackages(res.items);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  const refreshRules = useCallback(async () => {
    try {
      const res = await apiGet<{ items: KeywordRule[] }>("/api/keyword-rules");
      setRules(res.items);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  const refreshConfig = useCallback(async () => {
    try {
      const res = await apiGet<Record<string, unknown>>("/api/config");
      setConfig(res);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  useEffect(() => {
    refreshLive();
    const timer = window.setInterval(refreshLive, 1500);
    return () => window.clearInterval(timer);
  }, [refreshLive]);

  useEffect(() => {
    if (tab === "tasks") refreshTasks();
    if (tab === "history") refreshHistory();
    if (tab === "packages") refreshPackages();
    if (tab === "keywords") refreshRules();
    if (tab === "config") refreshConfig();
  }, [tab, refreshTasks, refreshHistory, refreshPackages, refreshRules, refreshConfig]);

  useEffect(() => {
    if (tab === "tasks") loadFailedTasks();
  }, [tab, loadFailedTasks]);

  const updateConcurrency = async (value: number) => {
    setConcurrency(value);
    try {
      await apiPost("/api/concurrency", { value });
      await refreshLive();
    } catch (e) {
      setError(String(e));
    }
  };

  const toggleDownloadState = async () => {
    if (!status) return;
    const next =
      status.download_state === "Downloading" ? "pause" : "continue";
    try {
      await apiPost("/api/download-state", { state: next });
      await refreshLive();
    } catch (e) {
      setError(String(e));
    }
  };

  const ITEM_PAGE_SIZE = 100;

  const fetchPackageItems = async (
    pkg: PackageItem,
    cursor: number | null,
    order: "asc" | "desc",
    keyword: string,
    types: string = itemTypeFilter,
    excludeTypes: string[] = itemExcludeTypes,
  ) => {
    try {
      const params = new URLSearchParams({
        limit: String(ITEM_PAGE_SIZE),
        order,
      });
      if (cursor !== null) params.set("cursor", String(cursor));
      if (keyword.trim()) params.set("keyword", keyword.trim());
      if (types) params.set("types", types);
      if (excludeTypes.length) params.set("exclude_types", excludeTypes.join(","));
      const res = await apiGet<{
        items: PackageRow[];
        total: number;
        has_more: boolean;
        next_cursor: number | null;
        backfilling?: boolean;
      }>(`/api/packages/${pkg.id}/items?${params}`);
      setPackageItems(res.items);
      setItemTotal(res.total ?? res.items.length);
      setItemHasMore(Boolean(res.has_more));
      setItemNextCursor(res.next_cursor ?? null);
      setItemKeyword(keyword.trim());
      setItemTypeFilter(types);
      setItemExcludeTypes(excludeTypes);
      if (res.backfilling && backfillRetriesRef.current < 3) {
        backfillRetriesRef.current += 1;
        setNotice("正在后台补全消息日期，稍后自动刷新...");
        window.setTimeout(() => {
          fetchPackageItems(pkg, cursor, order, keyword, types, excludeTypes);
        }, 3500);
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const loadPackageItems = async (
    pkg: PackageItem,
    keyword = "",
    types: string = itemTypeFilter,
    excludeTypes: string[] = itemExcludeTypes,
  ) => {
    backfillRetriesRef.current = 0;
    setSelectedPackage(pkg);
    setItemCursors([null]);
    await fetchPackageItems(pkg, null, itemOrder, keyword, types, excludeTypes);
  };

  const goNextItemPage = async () => {
    if (!selectedPackage || !itemHasMore || itemNextCursor === null) return;
    const cursor = itemNextCursor;
    await fetchPackageItems(
      selectedPackage,
      cursor,
      itemOrder,
      itemKeyword,
      itemTypeFilter,
      itemExcludeTypes,
    );
    setItemCursors((prev) => [...prev, cursor]);
  };

  const goPrevItemPage = async () => {
    if (!selectedPackage || itemCursors.length <= 1) return;
    const nextCursors = itemCursors.slice(0, -1);
    await fetchPackageItems(
      selectedPackage,
      nextCursors[nextCursors.length - 1],
      itemOrder,
      itemKeyword,
      itemTypeFilter,
      itemExcludeTypes,
    );
    setItemCursors(nextCursors);
  };

  const toggleItemOrder = async () => {
    const nextOrder = itemOrder === "asc" ? "desc" : "asc";
    setItemOrder(nextOrder);
    if (selectedPackage) {
      setItemCursors([null]);
      await fetchPackageItems(
        selectedPackage,
        null,
        nextOrder,
        itemKeyword,
        itemTypeFilter,
        itemExcludeTypes,
      );
    }
  };

  const applyTypeFilter = async (
    types: string,
    excludeTypes: string[] = itemExcludeTypes,
  ) => {
    setItemTypeFilter(types);
    setItemExcludeTypes(excludeTypes);
    if (selectedPackage) {
      setItemCursors([null]);
      await fetchPackageItems(
        selectedPackage,
        null,
        itemOrder,
        itemKeywordInput,
        types,
        excludeTypes,
      );
    }
  };

  const toggleExcludeType = async (token: string) => {
    const next = itemExcludeTypes.includes(token)
      ? itemExcludeTypes.filter((t) => t !== token)
      : [...itemExcludeTypes, token];
    await applyTypeFilter(itemTypeFilter, next);
  };

  const openEditPackage = (pkg: PackageItem) => {
    setEditPackage(pkg);
    setEditTitle(pkg.title ?? "");
    setEditType(pkg.package_type);
  };

  const savePackageEdit = async () => {
    if (!editPackage) return;
    try {
      await apiPatch(`/api/packages/${editPackage.id}`, {
        title: editTitle,
        package_type: editType,
      });
      if (selectedPackage?.id === editPackage.id) {
        setSelectedPackage({
          ...selectedPackage,
          title: editTitle,
          package_type: editType,
        });
      }
      setEditPackage(null);
      setNotice("资源包已更新");
      await refreshPackages();
    } catch (e) {
      setError(String(e));
    }
  };

  const deleteResourcePackage = async (pkg: PackageItem) => {
    if (
      !window.confirm(
        `确认删除资源包 #${pkg.id}（${pkg.title ?? "-"}）及其全部条目？`,
      )
    ) {
      return;
    }
    try {
      await apiDelete(`/api/packages/${pkg.id}`);
      if (selectedPackage?.id === pkg.id) {
        setSelectedPackage(null);
        setPackageItems([]);
      }
      setNotice(`资源包 #${pkg.id} 已删除`);
      await refreshPackages();
    } catch (e) {
      setError(String(e));
    }
  };

  const openPrunePackage = (pkg: PackageItem) => {
    setPruneTarget(pkg);
    setPruneKeepLast("");
    setPruneMinId("");
  };

  const submitPrunePackage = async () => {
    if (!pruneTarget) return;
    const body: Record<string, unknown> = {};
    if (pruneKeepLast.trim()) body.keep_last = Number(pruneKeepLast);
    if (pruneMinId.trim()) body.min_id = Number(pruneMinId);
    if (Object.keys(body).length === 0) {
      setError("请填写保留最后条数或最小消息 ID");
      return;
    }
    try {
      const res = await apiPost<{
        deleted_items: number;
        total_items: number;
        error?: string;
      }>(`/api/packages/${pruneTarget.id}/prune`, body);
      if (res.error) {
        setError(res.error);
      } else {
        setNotice(
          `已清理 ${res.deleted_items} 条旧条目，剩余 ${res.total_items} 条`,
        );
        const target = pruneTarget;
        setPruneTarget(null);
        await refreshPackages();
        if (selectedPackage?.id === target.id) {
          await loadPackageItems(
            selectedPackage,
            itemKeyword,
            itemTypeFilter,
            itemExcludeTypes,
          );
        }
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const rescanPackage = (pkg: PackageItem) => {
    setScanChatId(String(pkg.chat_id));
    setScanTitle(pkg.title ?? "");
    setScanType(pkg.package_type);
    setScanIncremental(false);
    setScanMinId("");
    setScanMaxId("");
    setScanStartDate("");
    setScanEndDate("");
    setNotice(
      `已填入资源包 #${pkg.id} 的扫描参数，可设置消息 ID / 日期范围后点击“开始扫描”`,
    );
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const deletePackageItem = async (pkg: PackageItem, item: PackageRow) => {
    if (!window.confirm(`确认从资源包删除消息 #${item.message_id}？`)) return;
    try {
      await apiDelete(`/api/packages/${pkg.id}/items/${item.id}`);
      setNotice(`已删除条目 #${item.message_id}`);
      await refreshPackages();
      await loadPackageItems(pkg, itemKeyword, itemTypeFilter, itemExcludeTypes);
    } catch (e) {
      setError(String(e));
    }
  };

  const backfillPackageDates = async (pkg: PackageItem) => {
    try {
      const res = await apiPost<{ scheduled: boolean; error?: string }>(
        `/api/packages/${pkg.id}/backfill-dates`,
        {},
      );
      if (res.error) {
        setError(res.error);
      } else {
        setNotice(
          res.scheduled
            ? "已开始后台补全消息日期，稍后自动刷新..."
            : "日期已完整，或 Telegram 客户端尚未就绪",
        );
        if (res.scheduled) {
          window.setTimeout(() => {
            fetchPackageItems(
              pkg,
              itemCursors[itemCursors.length - 1],
              itemOrder,
              itemKeyword,
              itemTypeFilter,
              itemExcludeTypes,
            );
          }, 3500);
        }
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const openItemDetail = async (pkg: PackageItem, item: PackageRow) => {
    setDetailTitle(`消息 #${item.message_id} 详情`);
    setDetail(null);
    setDetailLoading(true);
    try {
      const res = await apiGet<Record<string, unknown>>(
        `/api/packages/${pkg.id}/items/${item.id}`,
      );
      setDetail(res);
    } catch (e) {
      setError(String(e));
    } finally {
      setDetailLoading(false);
    }
  };

  const downloadPackageItem = async (pkg: PackageItem, item: PackageRow) => {
    setNotice("");
    setError("");
    try {
      const res = await apiPost<{ queued: number; error?: string }>(
        `/api/packages/${pkg.id}/items/${item.id}/download`,
        {},
      );
      if (res.error) {
        setError(res.error);
      } else {
        setNotice(`消息 #${item.message_id} 已加入下载队列（${res.queued} 条）`);
        await refreshLive();
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const downloadPackageAll = async (pkg: PackageItem) => {
    setNotice("");
    setError("");
    try {
      const res = await apiPost<{
        queued: number;
        total: number;
        error?: string;
      }>(`/api/packages/${pkg.id}/download`, { only_pending: true });
      if (res.error) {
        setError(res.error);
      } else if (res.total === 0) {
        setNotice("该资源包没有待下载条目");
      } else {
        setNotice(`已加入下载队列 ${res.queued}/${res.total} 条`);
        await refreshLive();
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const submitScan = async () => {
    setNotice("");
    setError("");
    if (!scanChatId.trim()) {
      setError("请填写频道 chat_id");
      return;
    }
    setScanning(true);
    try {
      const res = await apiPost<{ started: boolean; chat_id?: number; error?: string }>(
        "/api/packages/scan",
        {
          chat_id: Number(scanChatId),
          limit: Number(scanLimit) || 0,
          min_id: Number(scanMinId) || 0,
          max_id: Number(scanMaxId) || 0,
          start_date: scanStartDate || undefined,
          end_date: scanEndDate || undefined,
          title: scanTitle || undefined,
          package_type: scanType,
          incremental: scanIncremental,
        },
      );
      if (res.started) {
        setNotice(`已开始扫描频道 ${res.chat_id}`);
        await refreshPackages();
      } else {
        setError(res.error || "扫描未启动");
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setScanning(false);
    }
  };

  const addRule = async () => {
    if (!ruleGroup.trim()) {
      setError("请填写分组名");
      return;
    }
    const split = (text: string) =>
      text
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
    try {
      await apiPost("/api/keyword-rules", {
        group_name: ruleGroup.trim(),
        required_keywords: split(ruleRequired),
        include_keywords: split(ruleInclude),
        exclude_keywords: split(ruleExclude),
        enabled: ruleEnabled,
      });
      setRuleGroup("");
      setRuleRequired("");
      setRuleInclude("");
      setRuleExclude("");
      setRuleEnabled(true);
      setNotice("关键词规则已保存");
      await refreshRules();
    } catch (e) {
      setError(String(e));
    }
  };

  const removeRule = async (id: number) => {
    try {
      await apiDelete(`/api/keyword-rules/${id}`);
      await refreshRules();
    } catch (e) {
      setError(String(e));
    }
  };

  const removeFingerprint = async (item: HistoryItem) => {
    if (!item.file_unique_id) return;
    if (!window.confirm(`移除指纹 ${item.file_unique_id}？移除后可重新下载该文件。`)) {
      return;
    }
    try {
      await apiDelete(`/api/fingerprints/${encodeURIComponent(item.file_unique_id)}`);
      await refreshHistory();
    } catch (e) {
      setError(String(e));
    }
  };

  const filteredDownloads = downloads.filter((item) => {
    if (downloadFilter === "all") return true;
    return item.status === downloadFilter;
  });

  const activeCount = downloads.filter((d) => d.status === "downloading").length;
  const isRunning = status?.download_state === "Downloading";

  return (
    <div className="app-shell">
      <header className="topbar">
        <span className="brand">Telegram Media Downloader</span>
        {status && (
          <span className={`pill ${isRunning ? "running" : "paused"}`}>
            {isRunning ? "运行中" : "已暂停"}
          </span>
        )}
        {status && (
          <span className="pill">速度 {formatSpeed(status.download_speed)}</span>
        )}
        {status && <span className="pill">活跃下载 {activeCount}</span>}
        <span className="topbar-spacer" />
        {status && (
          <>
            <label className="checkbox-row">
              并发
              <select
                className="select"
                value={concurrency}
                onChange={(e) => updateConcurrency(Number(e.target.value))}
              >
                {[1, 2, 3, 4, 5, 6].map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <button className="btn" onClick={toggleDownloadState}>
              {isRunning ? "暂停" : "继续"}
            </button>
          </>
        )}
      </header>

      <nav className="tabs">
        {TABS.map((t) => (
          <button
            key={t.key}
            className={`tab-btn ${tab === t.key ? "active" : ""}`}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      <main className="content">
        {error && <div className="error-banner">{error}</div>}
        {notice && <div className="banner">{notice}</div>}

        {tab === "overview" && (
          <>
            {status?.throttle.cooling_down && (
              <div className="banner">
                冷却中：剩余 {status.throttle.cooldown_remaining}s
              </div>
            )}
            {status?.throttle.speed_limited && (
              <div className="banner">检测到静默限速，下载速度持续低于阈值</div>
            )}
            <section className="cards">
              <div className="card">
                <div className="card-label">下载状态</div>
                <div className="card-value">
                  {status ? (isRunning ? "运行中" : "已暂停") : "-"}
                </div>
              </div>
              <div className="card">
                <div className="card-label">总速度</div>
                <div className="card-value">
                  {status ? formatSpeed(status.download_speed) : "-"}
                </div>
              </div>
              <div className="card">
                <div className="card-label">活跃下载</div>
                <div className="card-value">{activeCount}</div>
              </div>
              <div className="card">
                <div className="card-label">并发数</div>
                <div className="card-value">{status?.max_download_task ?? "-"}</div>
              </div>
            </section>

            <section className="panel">
              <h2>任务状态计数</h2>
              {status && Object.keys(status.task_counts).length > 0 ? (
                <div className="toolbar">
                  {Object.entries(status.task_counts).map(([key, value]) => (
                    <span key={key} className="pill">
                      {statusLabel(key)}: {value}
                    </span>
                  ))}
                </div>
              ) : (
                <div className="empty">暂无任务记录</div>
              )}
            </section>

            <section className="panel">
              <h2>当前下载</h2>
              <DownloadTable items={downloads.slice(0, 20)} />
            </section>
          </>
        )}

        {tab === "downloads" && (
          <section className="panel">
            <h2>下载列表</h2>
            <div className="toolbar">
              {[
                ["all", "全部"],
                ["downloading", "下载中"],
                ["failed", "失败"],
                ["skipped", "已跳过"],
                ["success", "成功"],
              ].map(([value, label]) => (
                <button
                  key={value}
                  className={`subtab-btn ${downloadFilter === value ? "active" : ""}`}
                  onClick={() => setDownloadFilter(value)}
                >
                  {label}
                </button>
              ))}
              <span className="topbar-spacer" />
              <span className="muted">
                共 {filteredDownloads.length} 条（含本次运行的历史记录）
              </span>
            </div>
            <DownloadTable items={filteredDownloads} />
          </section>
        )}

        {tab === "tasks" && (
          <section className="panel">
            <h2>持久化任务</h2>
            <div className="toolbar">
              <button
                className="btn"
                onClick={loadFailedTasks}
                disabled={failedLoading}
              >
                {failedLoading ? "查询中..." : "查出失败任务"}
              </button>
              <button
                className="btn primary"
                onClick={() => retryFailedTasks(false)}
                disabled={selectedFailedKeys.length === 0}
              >
                恢复选中 ({selectedFailedKeys.length})
              </button>
              <button
                className="btn danger"
                onClick={() => retryFailedTasks(true)}
                disabled={failedTotal === 0}
              >
                恢复全部失败 ({failedTotal})
              </button>
              <button className="btn" onClick={cleanupTempFiles}>
                清理过期临时文件
              </button>
              <span className="topbar-spacer" />
              <span className="muted">
                恢复后优先断点续传；校验异常自动从头重下
              </span>
            </div>
            {failedTotal > failedTasks.length && (
              <div className="muted">
                共 {failedTotal} 条失败任务，仅显示前 {failedTasks.length} 条；
                “恢复全部失败”会处理全部失败任务
              </div>
            )}
            {failedTasks.length > 0 && (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th style={{ width: 32 }}>
                        <input
                          type="checkbox"
                          checked={
                            failedTasks.length > 0 &&
                            selectedFailedKeys.length === failedTasks.length
                          }
                          onChange={() =>
                            setSelectedFailedKeys(
                              selectedFailedKeys.length === failedTasks.length
                                ? []
                                : failedTasks
                                    .map((t) => t.task_key)
                                    .filter((k): k is string => Boolean(k)),
                            )
                          }
                        />
                      </th>
                      <th>任务键</th>
                      <th>频道</th>
                      <th>消息 ID</th>
                      <th>重试</th>
                      <th>类型</th>
                      <th>错误</th>
                      <th>更新时间</th>
                    </tr>
                  </thead>
                  <tbody>
                    {failedTasks.map((t) => {
                      const key = t.task_key ?? "";
                      return (
                        <tr key={t.id}>
                          <td>
                            <input
                              type="checkbox"
                              checked={selectedFailedKeys.includes(key)}
                              disabled={!key}
                              onChange={() =>
                                setSelectedFailedKeys((prev) =>
                                  prev.includes(key)
                                    ? prev.filter((item) => item !== key)
                                    : [...prev, key],
                                )
                              }
                            />
                          </td>
                          <td>{t.task_key ?? "-"}</td>
                          <td>{t.chat_id}</td>
                          <td>{t.message_id ?? "-"}</td>
                          <td>{t.retry_count ?? 0}</td>
                          <td>
                            {t.error_type === "transient"
                              ? "可恢复"
                              : t.error_type === "permanent"
                                ? "永久"
                                : "-"}
                          </td>
                          <td className="filename" title={t.error ?? ""}>
                            {t.error ?? "-"}
                          </td>
                          <td>{formatTime(t.updated_at)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {failedTasks.length === 0 && (
              <div className="empty">暂无失败任务</div>
            )}
            <h3>全部任务</h3>
            <div className="toolbar task-toolbar">
              <select
                className="select"
                value={taskStatusFilter}
                onChange={(e) => setTaskStatusFilter(e.target.value)}
              >
                <option value="">全部状态</option>
                <option value="running">进行中</option>
                <option value="pending">等待中</option>
                <option value="paused">已暂停</option>
                <option value="success">成功</option>
                <option value="failed">失败</option>
                <option value="skipped">已跳过</option>
              </select>
              <input
                className="input"
                placeholder="chat_id"
                value={taskChatFilter}
                onChange={(e) => setTaskChatFilter(e.target.value)}
              />
              <button className="btn" onClick={refreshTasks}>
                查询
              </button>
              <button className="btn" onClick={() => setAllTasksPaused(true)}>
                暂停全部
              </button>
              <button className="btn" onClick={() => setAllTasksPaused(false)}>
                继续全部
              </button>
            </div>
            <div className="table-wrap">
              <table className="tasks-table">
                <thead>
                  <tr>
                    <th className="col-secondary">ID</th>
                    <th>任务键</th>
                    <th className="col-secondary">类型</th>
                    <th className="col-secondary">频道</th>
                    <th>状态</th>
                    <th className="col-secondary">总数</th>
                    <th className="col-secondary">成功</th>
                    <th className="col-secondary">失败</th>
                    <th className="col-secondary">跳过</th>
                    <th className="col-secondary">重试</th>
                    <th className="col-secondary">下次重试</th>
                    <th className="col-secondary">错误</th>
                    <th className="col-secondary">创建时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {tasks.map((t) => (
                    <tr key={t.id}>
                      <td className="col-secondary">{t.id}</td>
                      <td>{t.task_key ?? "-"}</td>
                      <td className="col-secondary">{t.task_type}</td>
                      <td className="col-secondary">{t.chat_id}</td>
                      <td>
                        <StatusBadge status={t.status} />
                      </td>
                      <td className="col-secondary">{t.total_count ?? "-"}</td>
                      <td className="col-secondary">{t.success_count ?? "-"}</td>
                      <td className="col-secondary">{t.failed_count ?? "-"}</td>
                      <td className="col-secondary">{t.skipped_count ?? "-"}</td>
                      <td className="col-secondary">{t.retry_count ?? 0}</td>
                      <td className="col-secondary">
                        {t.next_retry_at ? formatTime(t.next_retry_at) : "-"}
                      </td>
                      <td
                        className="filename col-secondary"
                        title={t.error ?? ""}
                      >
                        {t.error ?? "-"}
                      </td>
                      <td className="col-secondary">{formatTime(t.created_at)}</td>
                      <td>
                        <div className="row-actions">
                          {t.task_key && (
                            <button
                              className="btn small"
                              onClick={() => openTaskDetail(t)}
                            >
                              详情
                            </button>
                          )}
                          {t.task_key &&
                          t.task_type === "download_message" &&
                          (t.status === "pending" || t.status === "running") ? (
                            <button
                              className="btn small"
                              onClick={() =>
                                setTaskPaused(t.task_key as string, true)
                              }
                            >
                              暂停
                            </button>
                          ) : null}
                          {t.task_key &&
                          t.task_type === "download_message" &&
                          t.status === "paused" ? (
                            <button
                              className="btn small primary"
                              onClick={() =>
                                setTaskPaused(t.task_key as string, false)
                              }
                            >
                              继续
                            </button>
                          ) : null}
                          {t.task_key &&
                          t.task_type === "download_message" &&
                          t.status === "pending" &&
                          t.next_retry_at ? (
                            <button
                              className="btn small"
                              onClick={() => retryTaskNow(t.task_key as string)}
                            >
                              立即重试
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {tasks.length === 0 && <div className="empty">暂无任务</div>}
            </div>
          </section>
        )}

        {tab === "history" && (
          <section className="panel">
            <h2>下载历史</h2>
            <div className="toolbar">
              <select
                className="select"
                value={historyStatusFilter}
                onChange={(e) => setHistoryStatusFilter(e.target.value)}
              >
                <option value="">全部状态</option>
                <option value="success">成功</option>
                <option value="failed">失败</option>
                <option value="skipped">已跳过</option>
              </select>
              <input
                className="input"
                placeholder="chat_id"
                value={historyChatFilter}
                onChange={(e) => setHistoryChatFilter(e.target.value)}
              />
              <button className="btn" onClick={refreshHistory}>
                查询
              </button>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>频道</th>
                    <th>消息 ID</th>
                    <th>文件名</th>
                    <th>类型</th>
                    <th>大小</th>
                    <th>状态</th>
                    <th>时间</th>
                    <th>指纹</th>
                  </tr>
                </thead>
                <tbody>
                  {history.map((h) => (
                    <tr key={h.id}>
                      <td>{h.chat_id}</td>
                      <td>{h.message_id}</td>
                      <td className="filename">{h.file_name ?? "-"}</td>
                      <td>{h.media_type ?? "-"}</td>
                      <td>{formatBytes(h.file_size)}</td>
                      <td>
                        <StatusBadge status={h.status} />
                      </td>
                      <td>{formatTime(h.created_at)}</td>
                      <td>
                        {h.file_unique_id ? (
                          <button
                            className="btn small danger"
                            onClick={() => removeFingerprint(h)}
                          >
                            移除指纹
                          </button>
                        ) : (
                          "-"
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {history.length === 0 && <div className="empty">暂无历史记录</div>}
            </div>
          </section>
        )}

        {tab === "packages" && (
          <>
            <section className="panel">
              <h2>触发频道扫描</h2>
              <div className="form-grid">
                <div className="field">
                  <label>频道 chat_id *</label>
                  <input
                    className="input"
                    value={scanChatId}
                    onChange={(e) => setScanChatId(e.target.value)}
                    placeholder="例如 -1001234567890"
                  />
                </div>
                <div className="field">
                  <label>扫描条数上限（0 为不限）</label>
                  <input
                    className="input"
                    value={scanLimit}
                    onChange={(e) => setScanLimit(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>起始消息 ID（可选）</label>
                  <input
                    className="input"
                    value={scanMinId}
                    onChange={(e) => setScanMinId(e.target.value)}
                    placeholder="例如 9000"
                  />
                </div>
                <div className="field">
                  <label>结束消息 ID（可选）</label>
                  <input
                    className="input"
                    value={scanMaxId}
                    onChange={(e) => setScanMaxId(e.target.value)}
                    placeholder="例如 10040"
                  />
                </div>
                <div className="field">
                  <label>开始日期（可选）</label>
                  <input
                    className="input"
                    type="date"
                    value={scanStartDate}
                    onChange={(e) => setScanStartDate(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>结束日期（可选）</label>
                  <input
                    className="input"
                    type="date"
                    value={scanEndDate}
                    onChange={(e) => setScanEndDate(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>包类型</label>
                  <select
                    className="select"
                    value={scanType}
                    onChange={(e) => setScanType(e.target.value)}
                  >
                    <option value="channel">channel</option>
                    <option value="comment">comment</option>
                  </select>
                </div>
                <div className="field">
                  <label>标题（可选）</label>
                  <input
                    className="input"
                    value={scanTitle}
                    onChange={(e) => setScanTitle(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={scanIncremental}
                      onChange={(e) => setScanIncremental(e.target.checked)}
                    />
                    增量扫描
                  </label>
                </div>
                <div className="field">
                  <button
                    className="btn primary"
                    onClick={submitScan}
                    disabled={scanning}
                  >
                    {scanning ? "提交中..." : "开始扫描"}
                  </button>
                </div>
              </div>
            </section>

            <section className="panel">
              <h2>资源包</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>频道</th>
                      <th>标题</th>
                      <th>类型</th>
                      <th>条目</th>
                      <th>总大小</th>
                      <th>状态</th>
                      <th>索引更新时间</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {packages.map((p) => (
                      <tr key={p.id}>
                        <td>{p.id}</td>
                        <td>{p.chat_id}</td>
                        <td className="filename">{p.title ?? "-"}</td>
                        <td>{p.package_type}</td>
                        <td>{p.total_items ?? "-"}</td>
                        <td>{formatBytes(p.total_size)}</td>
                        <td>
                          <StatusBadge status={p.status} />
                        </td>
                        <td>{formatTime(p.updated_at)}</td>
                        <td>
                          <div className="toolbar" style={{ marginBottom: 0 }}>
                            <button
                              className="btn small"
                              onClick={() => {
                                setItemKeywordInput("");
                                loadPackageItems(p, "");
                              }}
                            >
                              查看条目
                            </button>
                            <button
                              className="btn small"
                              onClick={() => openEditPackage(p)}
                            >
                              编辑
                            </button>
                            <button
                              className="btn small"
                              onClick={() => rescanPackage(p)}
                            >
                              重扫
                            </button>
                            <button
                              className="btn small"
                              onClick={() => openPrunePackage(p)}
                            >
                              清理
                            </button>
                            <button
                              className="btn small danger"
                              onClick={() => deleteResourcePackage(p)}
                            >
                              删除
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {packages.length === 0 && (
                  <div className="empty">暂无资源包，先触发一次扫描</div>
                )}
              </div>
            </section>

            {selectedPackage && (
              <section className="panel">
                <div className="toolbar">
                  <h2 style={{ margin: 0 }}>
                    资源包 #{selectedPackage.id} 条目
                    <span className="muted">
                      （{selectedPackage.title ?? "-"}）
                    </span>
                  </h2>
                  <span className="topbar-spacer" />
                  <button
                    className="btn small"
                    onClick={() => openEditPackage(selectedPackage)}
                  >
                    编辑
                  </button>
                  <button
                    className="btn small"
                    onClick={() => openPrunePackage(selectedPackage)}
                  >
                    清理旧条目
                  </button>
                  <button
                    className="btn small"
                    onClick={() => rescanPackage(selectedPackage)}
                  >
                    重扫
                  </button>
                  <button
                    className="btn small danger"
                    onClick={() => deleteResourcePackage(selectedPackage)}
                  >
                    删除
                  </button>
                  <button
                    className="btn primary"
                    onClick={() => downloadPackageAll(selectedPackage)}
                  >
                    全部加入下载
                  </button>
                </div>
                <div className="toolbar">
                  <input
                    className="input"
                    placeholder="按文件名搜索"
                    value={itemKeywordInput}
                    onChange={(e) => setItemKeywordInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        loadPackageItems(selectedPackage, itemKeywordInput);
                      }
                    }}
                  />
                  <button
                    className="btn"
                    onClick={() =>
                      loadPackageItems(selectedPackage, itemKeywordInput)
                    }
                  >
                    搜索
                  </button>
                  <button className="btn" onClick={toggleItemOrder}>
                    消息 ID {itemOrder === "asc" ? "升序 ↑" : "降序 ↓"}
                  </button>
                  <select
                    className="select"
                    value={itemTypeFilter}
                    onChange={(e) => applyTypeFilter(e.target.value)}
                    aria-label="媒体类型过滤"
                  >
                    {TYPE_FILTER_OPTIONS.map((option) => (
                      <option key={option.key || "all"} value={option.key}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  <button
                    className="btn"
                    onClick={() => backfillPackageDates(selectedPackage)}
                  >
                    补全日期
                  </button>
                  <span className="topbar-spacer" />
                  <span className="muted">
                    共 {itemTotal} 条
                    {itemKeyword ? `（关键词：${itemKeyword}）` : ""}
                    {itemTypeFilter
                      ? ` · 类型：${TYPE_LABELS[itemTypeFilter] ?? itemTypeFilter}`
                      : ""}
                    {itemExcludeTypes.length
                      ? ` · 隐藏：${itemExcludeTypes
                          .map((t) => TYPE_LABELS[t] ?? t)
                          .join("/")}`
                      : ""}{" "}
                    · 第 {itemCursors.length} 页
                  </span>
                  <button
                    className="btn small"
                    disabled={itemCursors.length <= 1}
                    onClick={goPrevItemPage}
                  >
                    上一页
                  </button>
                  <button
                    className="btn small"
                    disabled={!itemHasMore}
                    onClick={goNextItemPage}
                  >
                    下一页
                  </button>
                </div>
                <div className="toolbar">
                  <span className="muted">隐藏类型：</span>
                  {EXCLUDE_TYPE_OPTIONS.map((option) => (
                    <label className="checkbox-row" key={option.key}>
                      <input
                        type="checkbox"
                        checked={itemExcludeTypes.includes(option.key)}
                        onChange={() => toggleExcludeType(option.key)}
                      />
                      {option.label}
                    </label>
                  ))}
                  {(itemTypeFilter || itemExcludeTypes.length > 0) && (
                    <button
                      className="btn small"
                      onClick={() => applyTypeFilter("", [])}
                    >
                      清除类型筛选
                    </button>
                  )}
                </div>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>消息 ID</th>
                        <th>文件名</th>
                        <th>类型</th>
                        <th>大小</th>
                        <th>日期</th>
                        <th>已下载</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {packageItems.map((item) => (
                        <tr key={item.id}>
                          <td>{item.message_id}</td>
                          <td className="filename">{item.file_name ?? "-"}</td>
                          <td>{item.media_type ?? "-"}</td>
                          <td>{formatBytes(item.file_size)}</td>
                          <td>
                            {item.message_date ? (
                              formatTime(item.message_date)
                            ) : (
                              <span className="muted">待回填</span>
                            )}
                          </td>
                          <td>{item.downloaded ? "是" : "否"}</td>
                          <td>
                            <div className="toolbar" style={{ marginBottom: 0 }}>
                              <button
                                className="btn small"
                                onClick={() => openItemDetail(selectedPackage, item)}
                              >
                                查看详情
                              </button>
                              <button
                                className="btn small primary"
                                onClick={() =>
                                  downloadPackageItem(selectedPackage, item)
                                }
                              >
                                加入下载
                              </button>
                              <button
                                className="btn small danger"
                                onClick={() =>
                                  deletePackageItem(selectedPackage, item)
                                }
                              >
                                删除
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {packageItems.length === 0 && (
                    <div className="empty">该资源包暂无条目</div>
                  )}
                </div>
              </section>
            )}

          </>
        )}

        {tab === "keywords" && (
          <>
            <section className="panel">
              <h2>关键词规则是什么？</h2>
              <p className="muted" style={{ marginTop: 0 }}>
                关键词规则用于按“分组”描述筛选条件，后续供关键词监控任务匹配资源包 / 消息标题：
                保存规则后可复用于自动监控与下载（P2 规划）。
              </p>
              <div className="kv-grid">
                <div className="kv-row">
                  <span className="kv-key">必须关键词</span>
                  <span>全部命中才算匹配（AND）</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">包含关键词</span>
                  <span>至少命中一个即可（OR）</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">排除关键词</span>
                  <span>标题中出现任意一个则排除</span>
                </div>
              </div>
              <div className="banner" style={{ marginTop: 12, marginBottom: 0 }}>
                当前状态：规则可保存 / 删除，后台自动监控任务尚未接入（P2），
                暂时不会自动触发扫描或下载。
              </div>
            </section>

            <section className="panel">
              <h2>新增规则</h2>
              <div className="form-grid">
                <div className="field">
                  <label>分组名 *</label>
                  <input
                    className="input"
                    value={ruleGroup}
                    placeholder="例如：电影 / 动画"
                    onChange={(e) => setRuleGroup(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>必须关键词</label>
                  <input
                    className="input"
                    value={ruleRequired}
                    placeholder="逗号分隔，全部命中"
                    onChange={(e) => setRuleRequired(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>包含关键词</label>
                  <input
                    className="input"
                    value={ruleInclude}
                    placeholder="逗号分隔，命中任一"
                    onChange={(e) => setRuleInclude(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>排除关键词</label>
                  <input
                    className="input"
                    value={ruleExclude}
                    placeholder="逗号分隔，命中则排除"
                    onChange={(e) => setRuleExclude(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>状态</label>
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={ruleEnabled}
                      onChange={(e) => setRuleEnabled(e.target.checked)}
                    />
                    启用
                  </label>
                </div>
                <div className="field">
                  <label>&nbsp;</label>
                  <button className="btn primary" onClick={addRule}>
                    保存规则
                  </button>
                </div>
              </div>
              <p className="muted" style={{ marginBottom: 0 }}>
                示例：必须词「4K」+ 包含词「电影, 动画」+ 排除词「预告」
                → 标题必须含 4K，且含“电影”或“动画”，并且不含“预告”。
              </p>
            </section>

            <section className="panel">
              <h2>已有规则</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>分组名</th>
                      <th>必须关键词</th>
                      <th>包含关键词</th>
                      <th>排除关键词</th>
                      <th>状态</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rules.map((r) => (
                      <tr key={r.id}>
                        <td>{r.id}</td>
                        <td>{r.group_name}</td>
                        <td>{r.required_keywords.join(", ") || "-"}</td>
                        <td>{r.include_keywords.join(", ") || "-"}</td>
                        <td>{r.exclude_keywords.join(", ") || "-"}</td>
                        <td>
                          <span className={`badge ${r.enabled ? "success" : "skipped"}`}>
                            {r.enabled ? "启用" : "停用"}
                          </span>
                        </td>
                        <td>
                          <button
                            className="btn small danger"
                            onClick={() => removeRule(r.id)}
                          >
                            删除
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {rules.length === 0 && (
                  <div className="empty">暂无关键词规则，可在上方新增</div>
                )}
              </div>
            </section>
          </>
        )}

        {tab === "config" && (
          <section className="panel">
            <h2>运行配置（脱敏）</h2>
            {config ? (
              <div className="kv-grid">
                {Object.entries(config).map(([key, value]) => (
                  <div className="kv-row" key={key}>
                    <span className="kv-key">{key}</span>
                    <span>
                      {typeof value === "object"
                        ? JSON.stringify(value)
                        : String(value)}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="empty">加载中...</div>
            )}
          </section>
        )}
      </main>

      {editPackage && (
        <div className="modal-mask" onClick={() => setEditPackage(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <strong>编辑资源包 #{editPackage.id}</strong>
              <button className="btn small" onClick={() => setEditPackage(null)}>
                关闭
              </button>
            </div>
            <div className="modal-body">
              <div className="form-grid">
                <div className="field">
                  <label>标题</label>
                  <input
                    className="input"
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>类型</label>
                  <select
                    className="select"
                    value={editType}
                    onChange={(e) => setEditType(e.target.value)}
                  >
                    <option value="channel">channel</option>
                    <option value="comment">comment</option>
                  </select>
                </div>
                <div className="field">
                  <label>&nbsp;</label>
                  <button className="btn primary" onClick={savePackageEdit}>
                    保存
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {pruneTarget && (
        <div className="modal-mask" onClick={() => setPruneTarget(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <strong>清理资源包 #{pruneTarget.id} 旧条目</strong>
              <button className="btn small" onClick={() => setPruneTarget(null)}>
                关闭
              </button>
            </div>
            <div className="modal-body">
              <p className="muted" style={{ marginTop: 0 }}>
                以下条件可任选其一或同时使用，清理后不可恢复。
                保留最后 N 条适合“只需要最近几百条”的场景。
              </p>
              <div className="form-grid">
                <div className="field">
                  <label>保留最后 N 条（按消息 ID 倒序）</label>
                  <input
                    className="input"
                    value={pruneKeepLast}
                    placeholder="例如 500"
                    onChange={(e) => setPruneKeepLast(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>或：删除消息 ID 小于</label>
                  <input
                    className="input"
                    value={pruneMinId}
                    placeholder="例如 9741"
                    onChange={(e) => setPruneMinId(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>&nbsp;</label>
                  <button className="btn primary" onClick={submitPrunePackage}>
                    执行清理
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {(detail || detailLoading) && (
        <div className="modal-mask" onClick={() => setDetail(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <strong>{detailTitle}</strong>
              <button className="btn small" onClick={() => setDetail(null)}>
                关闭
              </button>
            </div>
            <div className="modal-body">
              {detailLoading ? (
                <div className="empty">加载中...</div>
              ) : (
                <pre className="json-view">{JSON.stringify(detail, null, 2)}</pre>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function DownloadTable({ items }: { items: DownloadItem[] }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>频道</th>
            <th>消息 ID</th>
            <th>文件名</th>
            <th>总大小</th>
            <th>进度</th>
            <th>速度</th>
            <th>状态</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr key={`${item.chat_id}-${item.message_id}`}>
              <td>{item.chat_id}</td>
              <td>{item.message_id}</td>
              <td className="filename">{item.file_name ?? "-"}</td>
              <td>{formatBytes(item.total_size)}</td>
              <td>
                <div className="toolbar" style={{ marginBottom: 0 }}>
                  <ProgressBar value={item.progress} />
                  <span className="muted">{item.progress}%</span>
                </div>
              </td>
              <td>{item.status === "downloading" ? formatSpeed(item.download_speed) : "-"}</td>
              <td>
                <StatusBadge status={item.status} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {items.length === 0 && <div className="empty">暂无下载记录</div>}
    </div>
  );
}
