/** Download failures may carry a JSON error inside an Axios Blob response. */
export async function apiErrorMessage(error: any, fallback: string): Promise<string> {
  let body = error?.response?.data;
  if (body instanceof Blob) {
    try { body = JSON.parse(await body.text()); } catch { body = null; }
  }
  if (typeof body?.error === 'string') return body.error;
  if (typeof error?.message === 'string') return error.message;
  return fallback;
}
