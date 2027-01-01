import { ButtonItem, Focusable, Navigation, PanelSection, PanelSectionRow, TextField, staticClasses } from "@decky/ui";
import { callable, definePlugin, useQuickAccessVisible } from "@decky/api";
import { useCallback, useEffect, useRef, useState } from "react";
import { FaTerminal } from "react-icons/fa";

type Answer<T> = { ok: true; data: T } | { ok: false; error: string };
type State = "needs-you" | "working" | "failed" | "done";
interface Thread { id: string; title: string; project: string; state: State; updatedAt: string; settled: boolean }
interface Message { id: string; role: "user" | "assistant"; text: string; cut: boolean; at: string }
interface Conversation { title: string; messages: Message[] }

const getThreads = callable<[], Answer<Thread[]>>("threads");
const getThread = callable<[id: string], Answer<Conversation>>("thread");
const sendMessage = callable<[id: string, text: string], Answer<null>>("send");
const getFullAppUrl = callable<[threadId: string, fresh: boolean], Answer<string>>("full_app_url");

const LABEL: Record<State, string> = { "needs-you": "Needs you", working: "Working", failed: "Failed", done: "Done" };
const COLOR: Record<State, string> = { "needs-you": "#ffc82c", working: "#59bf40", failed: "#ff6b6b", done: "#8b929a" };
const REFRESH_MS = 5000;

function ago(iso: string): string {
  const minutes = Math.floor((Date.now() - Date.parse(iso)) / 60000);
  if (!Number.isFinite(minutes)) return "";
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)} h ago`;
  return `${Math.floor(minutes / 1440)} d ago`;
}

async function openFullApp(threadId: string, fresh: boolean, onError: (text: string) => void) {
  const url = await getFullAppUrl(threadId, fresh);
  if (!url.ok) return onError(url.error);
  Navigation.CloseSideMenus();
  Navigation.NavigateToExternalWeb(url.data);
}

// Remembered so that closing and reopening the menu returns to the same thread.
let lastOpen: Thread | null = null;

function Content() {
  const visible = useQuickAccessVisible();
  const [threads, setThreads] = useState<Thread[] | null>(null);
  const [open, setOpen] = useState<Thread | null>(lastOpen);
  const [talk, setTalk] = useState<Conversation | null>(null);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [showSettled, setShowSettled] = useState(false);
  const loadedVersion = useRef("");
  const openId = open?.id;

  const select = (thread: Thread | null) => {
    lastOpen = thread;
    loadedVersion.current = "";
    setTalk(null); setDraft(""); setError(""); setOpen(thread);
  };

  const refresh = useCallback(async (stillWanted: () => boolean) => {
    const list = await getThreads();
    if (!stillWanted()) return;
    if (!list.ok) return setError(list.error);
    setThreads(list.data);
    setError("");
    if (!openId) return;
    // Only fetch the conversation again when the thread actually changed.
    const version = list.data.find((t) => t.id === openId)?.updatedAt ?? "gone";
    if (version === loadedVersion.current) return;
    const next = await getThread(openId);
    if (!stillWanted()) return;
    if (!next.ok) return setError(next.error);
    loadedVersion.current = version;
    setTalk(next.data);
  }, [openId]);

  // The only timer in the plugin. It exists while the panel is on screen and is removed when it closes.
  useEffect(() => {
    if (!visible) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try { await refresh(() => active); } catch { if (active) setError("The plugin isn't answering."); }
      if (active) timer = setTimeout(tick, REFRESH_MS);
    };
    tick();
    return () => { active = false; clearTimeout(timer); };
  }, [visible, refresh]);

  const send = async () => {
    if (!open || !draft.trim() || sending) return;
    setSending(true);
    try {
      const sent = await sendMessage(open.id, draft);
      if (!sent.ok) return setError(sent.error);
      setDraft("");
      loadedVersion.current = "";
      await refresh(() => lastOpen?.id === open.id);
    } catch {
      setError("The plugin isn't answering.");
    } finally {
      setSending(false);
    }
  };

  const problem = error && <PanelSectionRow><div style={{ color: COLOR.failed, padding: "8px 0" }}>{error}</div></PanelSectionRow>;

  if (open) {
    const state = threads?.find((t) => t.id === open.id)?.state ?? open.state;
    return (
      <PanelSection title={open.title}>
        <PanelSectionRow><ButtonItem layout="below" onClick={() => select(null)}>Back to chats</ButtonItem></PanelSectionRow>
        {problem}
        {!talk && !error && <PanelSectionRow>Loading…</PanelSectionRow>}
        {talk?.messages.length === 0 && <PanelSectionRow>No messages yet.</PanelSectionRow>}
        {talk && [...talk.messages].reverse().slice(0, 1).map((m) => <Bubble key={m.id} message={m} label="Latest" />)}
        <PanelSectionRow><div style={{ color: COLOR[state], padding: "4px 0" }}>{LABEL[state]}</div></PanelSectionRow>
        <PanelSectionRow>
          <TextField label="Reply" value={draft} disabled={sending} onChange={(e) => setDraft(e.target.value)} />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={sending || !draft.trim()} onClick={send}>{sending ? "Sending…" : "Send"}</ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow><ButtonItem layout="below" onClick={() => openFullApp(open.id, false, setError)}>Open in full app</ButtonItem></PanelSectionRow>
        {talk && [...talk.messages].reverse().slice(1).map((m) => <Bubble key={m.id} message={m} />)}
      </PanelSection>
    );
  }

  const current = threads?.filter((t) => !t.settled) ?? [];
  const settled = threads?.filter((t) => t.settled) ?? [];
  return (
    <>
      <PanelSection title="Chats">
        {problem}
        {!threads && !error && <PanelSectionRow>Loading…</PanelSectionRow>}
        {threads && !current.length && <PanelSectionRow>No active chats.</PanelSectionRow>}
        {current.map((t) => <Row key={t.id} thread={t} onOpen={select} />)}
        {settled.length > 0 && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={() => setShowSettled(!showSettled)}>
              {showSettled ? "Hide settled chats" : `Show settled chats (${settled.length})`}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {showSettled && settled.map((t) => <Row key={t.id} thread={t} onOpen={select} />)}
      </PanelSection>
      <PanelSection title="Full app">
        <PanelSectionRow><ButtonItem layout="below" onClick={() => openFullApp("", false, setError)}>Open T3 Code</ButtonItem></PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" description="Use this if the full app asks you to pair." onClick={() => openFullApp("", true, setError)}>
            Sign in again
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </>
  );
}

function Row({ thread, onOpen }: { thread: Thread; onOpen: (thread: Thread) => void }) {
  return (
    <PanelSectionRow>
      <ButtonItem
        layout="below"
        onClick={() => onOpen(thread)}
        description={<><span style={{ color: COLOR[thread.state] }}>{LABEL[thread.state]}</span>{` · ${ago(thread.updatedAt)}`}</>}
      >
        <div style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{thread.title}</div>
      </ButtonItem>
    </PanelSectionRow>
  );
}

function Bubble({ message, label }: { message: Message; label?: string }) {
  const mine = message.role === "user";
  return (
    <PanelSectionRow>
      {/* Focusable, so the D-pad can scroll through the conversation. */}
      <Focusable
        onActivate={() => {}}
        style={{ background: mine ? "#1a9fff33" : "#ffffff14", borderRadius: 4, padding: 8, margin: "4px 0", fontSize: 13, lineHeight: 1.4, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
      >
        <div style={{ color: "#b8bcbf", fontSize: 11 }}>{mine ? "You" : "Agent"}{label ? ` · ${label}` : ""}{` · ${ago(message.at)}`}</div>
        {message.text}{message.cut ? "\n… Open the full app to read the rest." : ""}
      </Focusable>
    </PanelSectionRow>
  );
}

export default definePlugin(() => ({
  name: "T3 Code",
  titleView: <div className={staticClasses.Title}>T3 Code</div>,
  content: <Content />,
  icon: <FaTerminal />,
}));
