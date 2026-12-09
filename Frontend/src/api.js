const DEFAULT_API_BASE =
  import.meta.env?.VITE_API_BASE_URL?.trim() || "/api";

/**
 * Base URL for every backend call.
 *
 * In Docker the nginx image serves the built SPA and reverse-proxies `/api`
 * to the FastAPI container, so the relative default needs no CORS handling.
 * For `npm run dev` set VITE_API_BASE_URL to the backend origin instead.
 */
export const API_BASE = DEFAULT_API_BASE.replace(/\/+$/, "");

const TOKEN_STORAGE_KEY = "access_token";

export function normalizeRole(role) {
  const normalized = String(role || "employee").trim().toLowerCase() || "employee";
  if (normalized === "admin" || normalized === "superadmin") {
    return "administrator";
  }
  return normalized;
}

export function hasRole(user, roles = []) {
  return roles.includes(normalizeRole(user?.role));
}

export function getCurrentUser() {
  const raw = localStorage.getItem("user");

  if (!raw) return null;

  try {
    const user = JSON.parse(raw);
    if (user && typeof user === "object") {
      user.role = normalizeRole(user.role);
    }
    return user;
  } catch {
    localStorage.removeItem("user");
    return null;
  }
}

export function getAccessToken() {
  return localStorage.getItem(TOKEN_STORAGE_KEY) || null;
}

export function setSession(user, accessToken) {
  localStorage.setItem(
    "user",
    JSON.stringify({ ...user, role: normalizeRole(user?.role) }),
  );

  if (accessToken) {
    localStorage.setItem(TOKEN_STORAGE_KEY, accessToken);
  }
}

export function setCurrentUser(user) {
  localStorage.setItem(
    "user",
    JSON.stringify({ ...user, role: normalizeRole(user?.role) }),
  );
}

export function logout() {
  localStorage.removeItem("user");
  localStorage.removeItem(TOKEN_STORAGE_KEY);
}

/** Builds `${API_BASE}${path}` with optional query parameters. */
export function apiUrl(path, params) {
  const query = new URLSearchParams();

  if (params) {
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null || value === "") continue;
      query.set(key, String(value));
    }
  }

  const suffix = query.toString() ? `?${query}` : "";

  return `${API_BASE}${path}${suffix}`;
}

/** Adds the bearer token to API requests. */
export function authHeaders(headers = {}) {
  const token = getAccessToken();

  if (!token) return headers;

  return { ...headers, Authorization: `Bearer ${token}` };
}

/**
  * Thin fetch wrapper that always resolves to parsed JSON and turns non-2xx
  * responses into an Error carrying the backend's `detail` message.
  */
export async function apiFetch(path, { params, ...options } = {}) {
  const response = await fetch(apiUrl(path, params), {
    ...options,
    headers: authHeaders(options.headers),
  });

  const text = await response.text();

  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!response.ok) {
    const detail =
      data && typeof data === "object" && data.detail
        ? data.detail
        : typeof data === "string" && data
          ? data
          : `Request failed with status ${response.status}`;

    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }

  return data;
}

export function uploadDecisionDocument(decisionId, file, onProgress = () => {}) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const formData = new FormData();
    formData.append("file", file);

    request.open("POST", apiUrl(`/decisions/${decisionId}/documents`));
    for (const [name, value] of Object.entries(authHeaders())) {
      request.setRequestHeader(name, value);
    }

    request.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    });

    request.addEventListener("load", () => {
      let data;
      try {
        data = JSON.parse(request.responseText || "{}");
      } catch {
        reject(new Error("The backend returned an invalid upload response."));
        return;
      }

      if (request.status < 200 || request.status >= 300) {
        reject(new Error(data.detail || "Could not upload the document."));
        return;
      }
      resolve(data);
    });

    request.addEventListener("error", () => {
      reject(new Error("Could not connect to the backend for document upload."));
    });

    request.send(formData);
  });
}

export async function openDocument(document, { download = false } = {}) {
  const popup = window.open("about:blank", "_blank");

  try {
    if (document.storage_provider === "supabase") {
      const access = await apiFetch(`/documents/${document.id}/access`, {
        params: download ? { download: true } : undefined,
      });
      if (popup) {
        popup.opener = null;
        popup.location.href = access.signed_url;
      } else {
        window.location.assign(access.signed_url);
      }
      return;
    }

    const response = await fetch(apiUrl(`/documents/${document.id}/download`), {
      headers: authHeaders(),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "Could not open this document.");
    }

    const objectUrl = URL.createObjectURL(await response.blob());
    if (popup) {
      popup.opener = null;
      popup.location.href = objectUrl;
    } else {
      window.location.assign(objectUrl);
    }
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60000);
  } catch (error) {
    popup?.close();
    throw error;
  }
}

/**
 * The page components call `fetch` directly for a handful of endpoints, so the
 * bearer token is attached once here rather than at every call site. Missing it
 * on any endpoint is not silent: the API answers 401 and the UI test suite
 * fails on unexpected 401 responses.
 */
export function installAuthInterceptor() {
  if (typeof window === "undefined") return;
  if (window.__edrpAuthPatched) return;

  const nativeFetch = window.fetch.bind(window);

  window.fetch = (input, init = {}) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : "";

    const isApiCall = url.startsWith(API_BASE) || url.includes("/api/");

    if (!isApiCall) return nativeFetch(input, init);

    const headers = authHeaders(
      init.headers instanceof Headers
        ? Object.fromEntries(init.headers.entries())
        : init.headers,
    );

    return nativeFetch(input, { ...init, headers });
  };

  window.__edrpAuthPatched = true;
}