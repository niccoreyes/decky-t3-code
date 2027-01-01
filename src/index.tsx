import type React from "react";
import { ButtonItem, Focusable, Navigation, PanelSection, PanelSectionRow, TextField, staticClasses } from "@decky/ui";
import { addEventListener, callable, definePlugin, removeEventListener, toaster, useQuickAccessVisible } from "@decky/api";
import { useEffect, useRef, useState } from "react";
import { FaTerminal } from "react-icons/fa";

type Answer<T> = { ok: true; data: T } | { ok: false; error: string };
type State = "needs-you" | "working" | "failed" | "done";
interface Thread { id: string; title: string; project: string; state: State; updatedAt: string; settled: boolean; parent: string | null; side: boolean }
interface Machine { id: string; name: string; threads: Thread[]; error: string }
interface Others { connected: boolean; machines: Machine[] }
interface Message { id: string; role: "user" | "assistant"; text: string; cut: boolean; at: string }
interface Conversation { title: string; messages: Message[] }
interface Option { label: string; description: string; value: string }
interface Question { id: string; text: string; multi: boolean; min: number; custom: boolean; options: Option[] }
interface Asked { requestId: string; questions: Question[] }
/** machine is "" for this device. */
interface Opened { machine: string; machineName: string; thread: Thread }

const watch = callable<[], void>("watch");
const unwatch = callable<[], void>("unwatch");
const lookAt = callable<[machine: string, id: string], void>("look_at");
const getThread = callable<[machine: string, id: string], Answer<Conversation>>("thread");
const sendMessage = callable<[machine: string, id: string, text: string], Answer<null>>("send");
const getQuestion = callable<[machine: string, id: string], Answer<Asked | null>>("question");
const sendAnswer = callable<[machine: string, id: string, request: string, replies: Record<string, string | string[]>], Answer<null>>("answer");
const connectMachines = callable<[], Answer<string>>("connect_machines");
const getFullAppUrl = callable<[machine: string, id: string, fresh: boolean], Answer<string>>("full_app_url");

const LABEL: Record<State, string> = { "needs-you": "Needs you", working: "Working", failed: "Failed", done: "Done" };
const COLOR: Record<State, string> = { "needs-you": "#ffc82c", working: "#59bf40", failed: "#ff6b6b", done: "#8b929a" };
const NOT_ANSWERING = "The plugin isn't answering.";

function ago(iso: string): string {
  const minutes = Math.floor((Date.now() - Date.parse(iso)) / 60000);
  if (!Number.isFinite(minutes)) return "";
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)} h ago`;
  return `${Math.floor(minutes / 1440)} d ago`;
}

/** Side chats directly after the chat they belong to. */
function nested(threads: Thread[]): Thread[] {
  const ids = new Set(threads.map((t) => t.id));
  const isChild = (t: Thread) => t.side && t.parent !== null && t.parent !== t.id && ids.has(t.parent);
  const out: Thread[] = [];
  const add = (t: Thread) => {
    if (out.includes(t)) return;
    out.push(t);
    threads.filter((c) => isChild(c) && c.parent === t.id).forEach(add);
  };
  threads.filter((t) => !isChild(t)).forEach(add);
  return out;
}

/** Calls `handler` for each of the backend's events while the component is shown. */
function useEvent<A extends unknown[]>(name: string, handler: (...args: A) => void) {
  const latest = useRef(handler);
  latest.current = handler;
  useEffect(() => {
    const listener = addEventListener<A>(name, (...args) => latest.current(...args));
    return () => removeEventListener(name, listener);
  }, [name]);
}

async function openPage(getUrl: () => Promise<Answer<string>>, onError: (text: string) => void) {
  try {
    const url = await getUrl();
    if (!url.ok) return onError(url.error);
    Navigation.CloseSideMenus();
    Navigation.NavigateToExternalWeb(url.data);
  } catch {
    onError(NOT_ANSWERING);
  }
}

// Remembered so that closing and reopening the menu returns to the same place without a blank panel.
const memory: { open: Opened | null; here: Thread[] | null; others: Others | null } = { open: null, here: null, others: null };

function Content() {
  const visible = useQuickAccessVisible();
  const [here, setHere] = useState(memory.here);
  const [others, setOthers] = useState(memory.others);
  const [open, setOpen] = useState(memory.open);
  const [error, setError] = useState("");
  const [othersError, setOthersError] = useState("");
  const [showSettled, setShowSettled] = useState(false);

  useEvent<[Answer<Thread[]>]>("here", (list) => {
    if (!list.ok) return setError(list.error);
    memory.here = list.data;
    setHere(list.data);
    setError("");
  });
  const keepOthers = (next: Others | null) => { memory.others = next; setOthers(next); };
  useEvent<[Answer<Others>]>("others", (list) => {
    if (!list.ok) return setOthersError(list.error);
    keepOthers(list.data);
    setOthersError("");
  });
  useEvent<[Machine]>("machine", (one) => {
    const now = memory.others;
    if (now) keepOthers({ ...now, machines: now.machines.map((m) => (m.id === one.id ? one : m)) });
  });

  const opened = useRef(open);
  opened.current = open;
  const start = () => watch()
    .then(() => opened.current && lookAt(opened.current.machine, opened.current.thread.id))
    .catch(() => setError(NOT_ANSWERING));
  // Live while the panel is on screen, and not at all otherwise.
  useEffect(() => {
    if (!visible) return;
    start();
    return () => { unwatch().catch(() => {}); };
  }, [visible]);
  useEffect(() => {
    if (visible) lookAt(open?.machine ?? "", open?.thread.id ?? "").catch(() => {});
  }, [open?.machine, open?.thread.id]);

  const select = (next: Opened | null) => { memory.open = next; setOpen(next); };

  const groups: Machine[] = [{ id: "", name: "This device", threads: here ?? [], error }, ...(others?.machines ?? [])];

  if (open) {
    const siblings = groups.find((g) => g.id === open.machine)?.threads ?? [];
    const fresh = siblings.find((t) => t.id === open.thread.id) ?? open.thread;
    const related = siblings.filter((t) => t.side && t.parent === open.thread.id);
    const parent = open.thread.side ? siblings.find((t) => t.id === open.thread.parent) : undefined;
    return (
      <Chat
        key={`${open.machine}/${open.thread.id}`}
        visible={visible}
        opened={{ ...open, thread: fresh }}
        parent={parent}
        sideChats={related}
        onOpen={(thread) => select({ ...open, thread })}
        onBack={() => select(null)}
      />
    );
  }

  const waiting = groups.flatMap((g) => g.threads.filter((t) => !t.settled && t.state === "needs-you").map((thread) => ({ machine: g.id, machineName: g.name, thread })));
  const settled = (here ?? []).filter((t) => t.settled);
  return (
    <>
      {waiting.length > 0 && (
        <PanelSection title={`Needs you (${waiting.length})`}>
          {waiting.map((w) => <Row key={`${w.machine}/${w.thread.id}`} thread={w.thread} place={w.machineName} onOpen={() => select(w)} />)}
        </PanelSection>
      )}
      {groups.map((g) => {
        const rows = nested(g.threads.filter((t) => !t.settled && t.state !== "needs-you"));
        return (
          <PanelSection key={g.id} title={g.name}>
            {g.error && <Line color={COLOR.failed}>{g.error}</Line>}
            {!g.error && !g.id && !here && <Line>Loading…</Line>}
            {!g.error && (g.id || here) && rows.length === 0 && <Line>Nothing else active.</Line>}
            {rows.map((t) => <Row key={t.id} thread={t} onOpen={() => select({ machine: g.id, machineName: g.name, thread: t })} />)}
            {!g.id && settled.length > 0 && (
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={() => setShowSettled(!showSettled)}>
                  {showSettled ? "Hide settled chats" : `Show settled chats (${settled.length})`}
                </ButtonItem>
              </PanelSectionRow>
            )}
            {!g.id && showSettled && nested(settled).map((t) => <Row key={t.id} thread={t} onOpen={() => select({ machine: "", machineName: g.name, thread: t })} />)}
          </PanelSection>
        );
      })}
      {(othersError || others?.connected === false) && (
        <PanelSection title="Other machines">
          {othersError && <Line color={COLOR.failed}>{othersError}</Line>}
          {others?.connected === false && (
            <>
              <Line>See and answer chats from the machines linked to T3 on this device. T3 asks you to approve it once. Choose full access there if you want to reply to full-access chats.</Line>
              <PanelSectionRow><ButtonItem layout="below" onClick={() => openPage(connectMachines, setOthersError)}>Connect</ButtonItem></PanelSectionRow>
            </>
          )}
        </PanelSection>
      )}
      <PanelSection>
        <PanelSectionRow>
          <ButtonItem layout="below" description="Only needed for a new chat on another machine, or after a lost connection." onClick={start}>Refresh</ButtonItem>
        </PanelSectionRow>
      </PanelSection>
      <PanelSection title="Full app">
        <PanelSectionRow><ButtonItem layout="below" onClick={() => openPage(() => getFullAppUrl("", "", false), setError)}>Open T3 Code</ButtonItem></PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" description="Use this if the full app asks you to pair." onClick={() => openPage(() => getFullAppUrl("", "", true), setError)}>
            Sign in again
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </>
  );
}

interface ChatProps { visible: boolean; opened: Opened; parent?: Thread; sideChats: Thread[]; onOpen: (thread: Thread) => void; onBack: () => void }

function Chat({ visible, opened, parent, sideChats, onOpen, onBack }: ChatProps) {
  const { machine, machineName, thread } = opened;
  const [talk, setTalk] = useState<Conversation | null>(null);
  const [asked, setAsked] = useState<Asked | null>(null);
  const [needsApproval, setNeedsApproval] = useState(false);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const shown = useRef(true);
  const reading = useRef(false);
  const again = useRef(false);
  const current = () => shown.current;

  const read = async () => {
    const next = await getThread(machine, thread.id);
    if (!current()) return;
    if (!next.ok) return setError(next.error);
    setTalk(next.data);
    setError("");
    if (thread.state !== "needs-you") {
      setAsked(null);
      setNeedsApproval(false);
    } else {
      const question = await getQuestion(machine, thread.id);
      if (!current()) return;
      // Keep the same object while the same question stands, so choices already made aren't lost.
      if (question.ok) setAsked((old) => (old && old.requestId === question.data?.requestId ? old : question.data));
      setNeedsApproval(question.ok && question.data === null);
    }
  };
  const latest = useRef(read);
  latest.current = read;
  /** Changes that arrive during a read lead to one more read, not a queue. */
  const load = async () => {
    again.current = true;
    if (reading.current) return;
    reading.current = true;
    try {
      while (again.current && shown.current) {
        again.current = false;
        await latest.current();
      }
    } catch {
      setError(NOT_ANSWERING);
    } finally {
      reading.current = false;
    }
  };
  useEffect(() => { shown.current = true; return () => { shown.current = false; }; }, []);
  // The list reports changes to chats on this device. Chats on other machines also report their own.
  useEffect(() => { if (visible) load(); }, [visible, thread.updatedAt, thread.state]);
  useEvent<[string, string]>("chat_changed", (where, id) => { if (visible && where === machine && id === thread.id) load(); });

  const during = async (action: () => Promise<Answer<null>>, after: () => void) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await action();
      if (!result.ok) return setError(result.error);
      after();
      await load();
    } catch {
      setError(NOT_ANSWERING);
    } finally {
      setBusy(false);
    }
  };

  const newestFirst = talk ? [...talk.messages].reverse() : [];
  const openFull = () => openPage(() => getFullAppUrl(machine, thread.id, false), setError);
  return (
    <PanelSection title={thread.title}>
      <PanelSectionRow><ButtonItem layout="below" onClick={onBack}>Back to chats</ButtonItem></PanelSectionRow>
      <Line><span style={{ color: COLOR[thread.state] }}>{LABEL[thread.state]}</span>{` · ${machineName}`}{thread.side ? " · Side chat" : ""}</Line>
      {error && <Line color={COLOR.failed}>{error}</Line>}
      {!talk && !error && <Line>Loading…</Line>}
      {talk && newestFirst.length === 0 && <Line>No messages yet.</Line>}
      {newestFirst.slice(0, 1).map((m) => <Bubble key={m.id} message={m} label="Latest" />)}
      {asked && <QuestionForm key={asked.requestId} asked={asked} busy={busy} onSend={(replies) => during(() => sendAnswer(machine, thread.id, asked.requestId, replies), () => setAsked(null))} />}
      {needsApproval && <Line color={COLOR["needs-you"]}>This chat is waiting for an approval. T3 only accepts that in the full app.</Line>}
      {!asked && !needsApproval && (
        <>
          <PanelSectionRow><TextField label="Reply" value={draft} disabled={busy} onChange={(e) => setDraft(e.target.value)} /></PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={busy || !draft.trim()} onClick={() => during(() => sendMessage(machine, thread.id, draft), () => setDraft(""))}>
              {busy ? "Sending…" : "Send"}
            </ButtonItem>
          </PanelSectionRow>
        </>
      )}
      <PanelSectionRow><ButtonItem layout="below" onClick={openFull}>Open in full app</ButtonItem></PanelSectionRow>
      {parent && <PanelSectionRow><ButtonItem layout="below" description="Main chat" onClick={() => onOpen(parent)}><Clipped>{parent.title}</Clipped></ButtonItem></PanelSectionRow>}
      {sideChats.map((t) => <Row key={t.id} thread={t} onOpen={() => onOpen(t)} />)}
      {newestFirst.slice(1).map((m) => <Bubble key={m.id} message={m} />)}
    </PanelSection>
  );
}

function QuestionForm({ asked, busy, onSend }: { asked: Asked; busy: boolean; onSend: (replies: Record<string, string | string[]>) => void }) {
  const [picked, setPicked] = useState<Record<string, string[]>>({});
  const [typed, setTyped] = useState<Record<string, string>>({});

  const choose = (q: Question, value: string) => {
    const now = picked[q.id] ?? [];
    setPicked({ ...picked, [q.id]: !q.multi ? [value] : now.includes(value) ? now.filter((v) => v !== value) : [...now, value] });
    if (!q.multi) setTyped({ ...typed, [q.id]: "" });
  };
  const type = (q: Question, text: string) => {
    setTyped({ ...typed, [q.id]: text });
    if (!q.multi && text) setPicked({ ...picked, [q.id]: [] });
  };
  const values = (q: Question) => [...(picked[q.id] ?? []), ...((typed[q.id] ?? "").trim() ? [typed[q.id].trim()] : [])];
  const complete = asked.questions.every((q) => values(q).length >= (q.multi ? q.min : 1));

  return (
    <>
      {asked.questions.map((q) => (
        <div key={q.id}>
          <Line><b>{q.text}</b></Line>
          {q.options.map((o) => (
            <PanelSectionRow key={o.value}>
              <ButtonItem layout="below" disabled={busy} description={o.description || undefined} onClick={() => choose(q, o.value)}>
                {(picked[q.id] ?? []).includes(o.value) ? "✓ " : ""}{o.label}
              </ButtonItem>
            </PanelSectionRow>
          ))}
          {q.custom && <PanelSectionRow><TextField label="Your own answer" value={typed[q.id] ?? ""} disabled={busy} onChange={(e) => type(q, e.target.value)} /></PanelSectionRow>}
        </div>
      ))}
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={busy || !complete} onClick={() => onSend(Object.fromEntries(asked.questions.map((q) => [q.id, q.multi ? values(q) : values(q)[0]])))}>
          {busy ? "Sending…" : "Send answer"}
        </ButtonItem>
      </PanelSectionRow>
    </>
  );
}

function Row({ thread, place, onOpen }: { thread: Thread; place?: string; onOpen: () => void }) {
  const notes = [place, thread.side ? "Side chat" : "", ago(thread.updatedAt)].filter(Boolean).join(" · ");
  return (
    <PanelSectionRow>
      <div style={{ marginLeft: thread.side && !place ? 16 : 0 }}>
        <ButtonItem layout="below" onClick={onOpen} description={<><span style={{ color: COLOR[thread.state] }}>{LABEL[thread.state]}</span>{` · ${notes}`}</>}>
          <Clipped>{thread.title}</Clipped>
        </ButtonItem>
      </div>
    </PanelSectionRow>
  );
}

const Clipped = ({ children }: { children: React.ReactNode }) => <div style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{children}</div>;
const Line = ({ children, color }: { children: React.ReactNode; color?: string }) => <PanelSectionRow><div style={{ color, padding: "8px 0", lineHeight: 1.4 }}>{children}</div></PanelSectionRow>;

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

export default definePlugin(() => {
  // If Steam's interface restarted with the panel open, nothing may stay live in the background.
  unwatch().catch(() => {});
  const connected = addEventListener<[boolean]>("machines_connected", (ok) => {
    toaster.toast({ title: "T3 Code", body: ok ? "Connected. Open the panel to see your other machines." : "Your other machines weren't connected." });
  });
  return {
    name: "T3 Code",
    titleView: <div className={staticClasses.Title}>T3 Code</div>,
    content: <Content />,
    icon: <FaTerminal />,
    onDismount: () => {
      removeEventListener("machines_connected", connected);
      unwatch().catch(() => {});
    },
  };
});
