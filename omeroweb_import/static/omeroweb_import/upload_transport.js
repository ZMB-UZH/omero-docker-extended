// One transfer owns its requests and backoff. Never replay a multipart batch:
// it has no server receipt identifying the entire batch.
(function installUploadTransport() {
    'use strict';

    // Inputs: binary digest or nonce. Output: lowercase hexadecimal.
    function hex(bytes) {
        return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
    }

    // Inputs: one transfer's cancellation signal. Output: a short, cancellable delay.
    function backoff(signal) {
        return new Promise((resolve, reject) => {
            signal.throwIfAborted();
            const timer = setTimeout(() => {
                signal.removeEventListener('abort', cancel);
                resolve();
            }, 500);

            // Inputs: abort event. Output: no pending timer or request.
            function cancel() {
                clearTimeout(timer);
                reject(signal.reason);
            }
            signal.addEventListener('abort', cancel, { once: true });
        });
    }

    class UploadTransport {
        // Inputs: page request/response helpers and time limit. Output: isolated transfer.
        constructor({ setHeaders, parse, failure, timeout }) {
            this.controller = new AbortController();
            this.setHeaders = setHeaders;
            this.parse = parse;
            this.failure = failure;
            this.timeout = timeout;
        }

        // Inputs: none. Output: all pending work signaled to stop.
        cancel() {
            this.controller.abort(new DOMException('Upload canceled.', 'AbortError'));
        }

        // Inputs: stable start payload. Output: a single server job, even after response loss.
        start(url, manifest) {
            const id = globalThis.crypto?.getRandomValues
                ? 'v2-' + hex(crypto.getRandomValues(new Uint8Array(16)))
                : undefined;
            return this.send(url, {
                body: JSON.stringify({ ...manifest, client_upload_id: id }),
                context: 'Starting upload',
                retry: Boolean(id),
                json: true,
            });
        }

        // Inputs: actual file, path and range. Output: receipt for these bytes only.
        async chunk(url, file, path, start, end, progress) {
            this.controller.signal.throwIfAborted();
            const part = file.slice(start, end);
            const body = new FormData();
            body.append('upload_mode', 'chunked');
            body.append('relative_path', path);
            body.append('chunk_start', String(start));
            body.append('chunk_end', String(end));
            body.append('file_size', String(file.size));
            body.append('is_last_chunk', end === file.size ? '1' : '0');
            // On non-secure LAN origins the server performs the replay comparison.
            if (globalThis.crypto?.subtle) {
                const digest = await crypto.subtle.digest('SHA-256', await part.arrayBuffer());
                body.append('chunk_sha256', hex(new Uint8Array(digest)));
            }
            body.append('file', part, file.name || path.split('/').pop());
            return this.send(url, {
                body, context: 'Uploading file chunk', retry: true, progress,
            });
        }

        // Inputs: validated batch and progress handler. Output: one non-replayed response.
        batch(url, body, progress) {
            return this.send(url, { body, context: 'Uploading files', progress });
        }

        // Inputs: same-origin URL and immutable request. Output: application JSON or error.
        async send(url, request) {
            const { signal } = this.controller;
            const target = new URL(url, window.location.href);
            if (target.origin !== window.location.origin) {
                throw new Error('Upload destination must use the current origin.');
            }
            for (let attempt = 0; ; attempt += 1) {
                signal.throwIfAborted();
                const xhr = await this.post(target, request);
                signal.throwIfAborted();
                const temporary = [0, 502, 503, 504].includes(xhr.status);
                if (temporary && request.retry && !attempt && !xhr.getResponseHeader('Retry-After')) {
                    await backoff(signal);
                    continue;
                }
                const data = this.parse(
                    xhr.responseText, xhr.getResponseHeader('content-type'), xhr.status,
                    request.context, xhr.responseURL, target.href
                );
                if (xhr.status < 200 || xhr.status >= 300 || !data?.ok) {
                    throw new Error(this.failure(xhr.status, data?.error));
                }
                return data;
            }
        }

        // Inputs: one POST attempt. Output: completed XHR; cancellation never retries.
        post(url, { body, progress, json }) {
            const { signal } = this.controller;
            return new Promise((resolve, reject) => {
                const xhr = new XMLHttpRequest();
                xhr.open('POST', url);
                xhr.timeout = this.timeout;
                this.setHeaders(json ? { 'Content-Type': 'application/json' } : {}, xhr);
                // Inputs: cancellation signal. Output: active upload request aborted.
                const abort = () => xhr.abort();
                // Inputs: settled request. Output: abort listener detached.
                const cleanup = () => signal.removeEventListener('abort', abort);
                signal.addEventListener('abort', abort, { once: true });
                xhr.onloadend = () => {
                    cleanup();
                    if (signal.aborted) {
                        reject(signal.reason);
                    } else {
                        resolve(xhr);
                    }
                };
                if (progress) {
                    xhr.upload.onprogress = (event) => {
                        if (event.lengthComputable && event.total > 0) {
                            progress(Math.min(1, event.loaded / event.total));
                        }
                    };
                }
                try {
                    xhr.send(body);
                } catch (error) {
                    cleanup();
                    reject(error);
                }
            });
        }
    }

    window.OmeroUploadTransport = UploadTransport;
}());
