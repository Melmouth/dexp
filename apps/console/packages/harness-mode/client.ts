import { isProductEvent, type ProductEvent, type Identity } from "./contracts";
export class ServiceError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}
export class StalePresentationResponse extends Error {}
export class ProductClient {
  private presentationEpoch = 0;
  private presentationAbort = new AbortController();
  private identity: Pick<Identity, "user_id" | "tenant_id"> | null = null;
  setIdentity(identity: Pick<Identity, "user_id" | "tenant_id">) {
    this.identity = {
      user_id: identity.user_id,
      tenant_id: identity.tenant_id,
    };
  }
  invalidatePresentation() {
    this.presentationEpoch++;
    this.presentationAbort.abort();
    this.presentationAbort = new AbortController();
    this.identity = null;
  }
  private authorityHeaders(path: string): Record<string, string> {
    if (
      !this.identity ||
      !path.startsWith("/api/v1/") ||
      /^\/api\/v1\/(me|status)(?:\?|$)/.test(path)
    )
      return {};
    return {
      "X-Harness-Actor": this.identity.user_id,
      ...(this.identity.tenant_id
        ? { "X-Harness-Tenant": this.identity.tenant_id }
        : {}),
    };
  }
  private scopedSignal(signal?: AbortSignal | null) {
    return signal
      ? AbortSignal.any([signal, this.presentationAbort.signal])
      : this.presentationAbort.signal;
  }
  constructor(
    private base = "",
    private fetcher: typeof fetch = globalThis.fetch.bind(globalThis),
  ) {}
  async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    if (!path.startsWith("/") || path.startsWith("//"))
      throw new Error("Invalid server path");
    const epoch = this.presentationEpoch;
    const r = await this.fetcher(`${this.base}${path}`, {
      ...init,
      credentials: "include",
      signal: this.scopedSignal(init.signal),
      headers: {
        Accept: "application/json",
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...init.headers,
        ...this.authorityHeaders(path),
      },
    }).catch((error: unknown) => {
      if (epoch !== this.presentationEpoch)
        throw new StalePresentationResponse();
      throw error;
    });
    const result = await r.json().catch(() => ({}));
    if (epoch !== this.presentationEpoch) throw new StalePresentationResponse();
    if (!r.ok) {
      const error = result.error ?? result.detail ?? result;
      const invalidRequest = r.status === 422 && Array.isArray(error);
      throw new ServiceError(
        r.status,
        invalidRequest
          ? "invalid_request"
          : String(error.code ?? "request_failed"),
        typeof error.message === "string"
          ? error.message
          : invalidRequest
            ? "Les paramètres envoyés ne sont pas acceptés par le serveur."
            : r.status === 401
              ? "Connectez-vous pour poursuivre."
              : "Le service n’a pas pu terminer cette demande.",
      );
    }
    return result as T;
  }
  async upload<T>(
    path: string,
    file: File,
    idempotencyKey: string,
    onProgress: (percent: number) => void,
    signal: AbortSignal,
  ): Promise<T> {
    if (!path.startsWith("/") || path.startsWith("//"))
      throw new Error("Invalid server path");
    const epoch = this.presentationEpoch;
    signal = this.scopedSignal(signal);
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      const abort = () => xhr.abort();
      const finish = () => signal.removeEventListener("abort", abort);
      xhr.open("POST", `${this.base}${path}`);
      xhr.withCredentials = true;
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.setRequestHeader("Idempotency-Key", idempotencyKey);
      xhr.setRequestHeader("Accept", "application/json");
      for (const [name, value] of Object.entries(this.authorityHeaders(path)))
        xhr.setRequestHeader(name, value);
      xhr.upload.onprogress = (event) => {
        if (
          epoch === this.presentationEpoch &&
          !signal.aborted &&
          event.lengthComputable
        )
          onProgress(Math.round((event.loaded / event.total) * 100));
      };
      xhr.onload = () => {
        finish();
        if (epoch !== this.presentationEpoch)
          return reject(new StalePresentationResponse());
        let result: Record<string, any> = {};
        try {
          result = JSON.parse(xhr.responseText);
        } catch {
          /* handled by HTTP status */
        }
        if (xhr.status >= 200 && xhr.status < 300) resolve(result as T);
        else {
          const error = result.error ?? result.detail ?? result;
          reject(
            new ServiceError(
              xhr.status,
              String(error.code ?? "upload_failed"),
              typeof error.message === "string"
                ? error.message
                : "Le dépôt du document n’a pas abouti.",
              error.details,
            ),
          );
        }
      };
      xhr.onerror = () => {
        finish();
        reject(
          new Error(
            "Le dépôt a été interrompu. Réessayez pour vérifier son résultat.",
          ),
        );
      };
      xhr.onabort = () => {
        finish();
        reject(
          epoch !== this.presentationEpoch
            ? new StalePresentationResponse()
            : new DOMException("Dépôt annulé", "AbortError"),
        );
      };
      signal.addEventListener("abort", abort, { once: true });
      if (signal.aborted) {
        finish();
        reject(
          epoch !== this.presentationEpoch
            ? new StalePresentationResponse()
            : new DOMException("Dépôt annulé", "AbortError"),
        );
        return;
      }
      xhr.send(file);
    });
  }
  async events(
    sessionId: string,
    after: number,
    onEvent: (event: ProductEvent) => void,
    signal: AbortSignal,
    onConnected?: () => void,
  ): Promise<void> {
    const epoch = this.presentationEpoch;
    signal = this.scopedSignal(signal);
    const r = await this.fetcher(
      `${this.base}/api/v1/sessions/${encodeURIComponent(sessionId)}/stream?after=${after}`,
      {
        credentials: "include",
        headers: {
          Accept: "text/event-stream",
          ...this.authorityHeaders("/api/v1/sessions"),
        },
        signal,
      },
    ).catch((error: unknown) => {
      if (epoch !== this.presentationEpoch)
        throw new StalePresentationResponse();
      throw error;
    });
    if (epoch !== this.presentationEpoch || signal.aborted) {
      await r.body?.cancel().catch(() => {});
      return;
    }
    if (!r.ok) {
      const result = await r.json().catch(() => ({}));
      const error = result.error ?? result.detail ?? result;
      throw new ServiceError(
        r.status,
        String(error.code ?? "stream_unavailable"),
        typeof error.message === "string"
          ? error.message
          : r.status === 401
            ? "Votre connexion a expiré."
            : "La connexion au service a été interrompue.",
      );
    }
    if (!r.body) throw new Error("Streaming unavailable");
    const reader = r.body.getReader(),
      decoder = new TextDecoder();
    let buffer = "";
    const abort = () => {
      void reader.cancel().catch(() => {});
    };
    signal.addEventListener("abort", abort, { once: true });
    try {
      if (signal.aborted || epoch !== this.presentationEpoch) return;
      onConnected?.();
      for (;;) {
        const { done, value } = await reader.read();
        if (epoch !== this.presentationEpoch) return;
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        if (buffer.length > 2_000_000)
          throw new Error("Event exceeds transport limit");
        buffer = buffer.replace(/\r\n/g, "\n");
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const data = block
            .split("\n")
            .filter((l) => l.startsWith("data:"))
            .map((l) => l.slice(5).trimStart())
            .join("\n");
          if (!data) continue;
          let event;
          try {
            event = JSON.parse(data);
          } catch {
            throw new Error("Malformed server event");
          }
          const control = /^event:\s*(\S+)\s*$/m.exec(block)?.[1];
          if (control === "authentication.expired")
            throw new ServiceError(
              401,
              ["identity_revoked", "identity_changed"].includes(event?.code)
                ? event.code
                : "identity_expired",
              event?.code === "identity_revoked"
                ? "Votre connexion a été révoquée."
                : event?.code === "identity_changed"
                  ? "Votre compte actif a changé."
                  : "Votre connexion a expiré.",
            );
          if (control === "presentation.invalidated")
            throw new ServiceError(
              event?.code === "identity_revoked" ? 401 : 403,
              String(event?.code ?? "session_access_revoked"),
              event?.code === "identity_revoked"
                ? "Votre connexion a été révoquée."
                : "L’accès à cette conversation a été retiré. Rechargez votre espace.",
            );
          if (epoch !== this.presentationEpoch) return;
          if (isProductEvent(event)) {
            if (event.session_id !== sessionId)
              throw new Error("Event belongs to another session");
            onEvent(event);
          }
        }
      }
    } finally {
      signal.removeEventListener("abort", abort);
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }
}
