import { ApiError } from "../api/client";

export const NO_GATEWAY =
  "The page cannot reach the FaultWeave gateway. Check that Docker Desktop is open and the FaultWeave containers are running, then try again.";
export const LOGIN_ENDED =
  "Your login ended (it lasts 15 minutes). Log in again and you will return to the same case.";

/** One plain sentence about what went wrong and what to do. */
export function friendlyError(caught: unknown): string {
  if (!(caught instanceof ApiError)) {
    return caught instanceof Error && caught.message
      ? caught.message
      : "Something unexpected happened on this page. Refresh it; your case is saved.";
  }
  if (caught.status === 401) return LOGIN_ENDED;
  if (!caught.message) {
    return caught.status === 0 || caught.status >= 500
      ? NO_GATEWAY
      : `The gateway refused the request (code ${caught.status}).`;
  }
  if (caught.message === "Required backend service is unavailable") {
    return "A FaultWeave service has stopped or is not answering. Check the containers in Docker Desktop, then press Start new demo.";
  }
  if (caught.status === 404 && caught.message === "Demo session not found") {
    return "This case is no longer saved on the server. Press Start new demo.";
  }
  return caught.message;
}
