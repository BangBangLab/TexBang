import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { emptySession, receive, type Send } from "./state";

type Connection = "connecting" | "connected" | "retrying" | "closed" | "revoked";

/** Reconnect only after transport loss. A server close can mean revocation,
 *  a terminal switch, or an expired instance, none of which should respawn
 *  an agent. Prompts and decisions are never automatically retransmitted. */
export function useGuiSession(projectId: string, windowId: string, revision: number) {
  const [session, dispatch] = useReducer(receive, emptySession);
  const [connection, setConnection] = useState<Connection>("connecting");
  const socket = useRef<WebSocket | null>(null);

  useEffect(() => {
    const url = new URL(`/api/projects/${encodeURIComponent(projectId)}/agent/gui`, window.location.href);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    url.searchParams.set("windowId", windowId);
    let delay = 800;
    let timer: number | undefined;
    setConnection("connecting");
    function connect() {
      const ws = new WebSocket(url.href);
      socket.current = ws;
      ws.onmessage = ({ data }) => {
        if (socket.current !== ws) return;
        try {
          const event = JSON.parse(data);
          if (event.type === "snapshot" || event.type === "ready") {
            delay = 800;
            setConnection("connected");
          }
          dispatch(event);
        } catch {
          ws.close(4000);
        }
      };
      ws.onclose = ({ code }) => {
        if (socket.current !== ws) return;
        socket.current = null;
        if ([1008, 4401, 4403].includes(code)) {
          dispatch({ type: "reset" });
          setConnection("revoked");
        } else if ([1000, 1011, 4000].includes(code)) {
          setConnection("closed");
        } else {
          setConnection("retrying");
          timer = window.setTimeout(connect, delay);
          delay = Math.min(delay * 2, 12000);
        }
      };
    }
    connect();
    return () => {
      window.clearTimeout(timer);
      const current = socket.current;
      socket.current = null;
      current?.close();
    };
  }, [projectId, windowId, revision]);

  const send = useCallback<Send>((message) => {
    if (socket.current?.readyState !== WebSocket.OPEN) return false;
    socket.current.send(JSON.stringify(message));
    if (message.type === "new" || message.type === "mode" || message.type === "model" || message.type === "effort") {
      dispatch({ type: "configuring" });
    }
    return true;
  }, []);
  return { session, connection, send };
}
