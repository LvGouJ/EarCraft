import { webview } from '@kit.ArkWeb';
import { common } from '@kit.AbilityKit';
import { fileIo, picker } from '@kit.CoreFileKit';
import { BusinessError } from '@kit.BasicServicesKit';
import { promptAction } from '@kit.ArkUI';

const ORIGIN: string = 'https://earcraft.local';
const RANGE_PATTERN: RegExp = /^bytes=([0-9]*)-([0-9]*)$/i;
const MIME_TYPES: Map<string, string> = new Map<string, string>([
  ['html', 'text/html'], ['css', 'text/css'], ['js', 'text/javascript'],
  ['json', 'application/json'], ['svg', 'image/svg+xml'], ['webmanifest', 'application/manifest+json'],
  ['wav', 'audio/wav'], ['flac', 'audio/flac'], ['mp3', 'audio/mpeg'], ['m4a', 'audio/mp4'],
  ['ogg', 'audio/ogg'], ['webm', 'video/webm'], ['mp4', 'video/mp4']
]);

interface ByteRange {
  start: number;
  end: number;
}

function parseByteRange(header: string, size: number): ByteRange | null {
  const match = RANGE_PATTERN.exec(header.trim());
  if (!match || size === 0) return null;
  const first = match[1];
  const last = match[2];
  if (first.length === 0) {
    const suffix = Math.min(Number(last), size);
    if (suffix === 0) return null;
    return { start: size - suffix, end: size - 1 };
  }
  const start = Math.min(Number(first), size);
  const end = last.length > 0 ? Math.min(Number(last), size - 1) : size - 1;
  if (start >= size || end < start) return null;
  return { start, end };
}

function response(status: number, reason: string, mime: string, data: ArrayBuffer,
  length: number, contentRange?: string): WebResourceResponse {
  const result = new WebResourceResponse();
  const headers: Header[] = [
    { headerKey: 'Accept-Ranges', headerValue: 'bytes' },
    { headerKey: 'Content-Length', headerValue: length.toString() }
  ];
  if (contentRange) headers.push({ headerKey: 'Content-Range', headerValue: contentRange });
  result.setResponseCode(status);
  result.setReasonMessage(reason);
  result.setResponseMimeType(mime);
  if (mime.startsWith('text/') || mime === 'application/json' || mime === 'application/manifest+json' ||
    mime === 'image/svg+xml') {
    result.setResponseEncoding('UTF-8');
  }
  result.setResponseHeader(headers);
  result.setResponseData(data);
  result.setResponseIsReady(true);
  return result;
}

function emptyResponse(status: number, reason: string, contentRange?: string): WebResourceResponse {
  return response(status, reason, 'text/plain', new ArrayBuffer(0), 0, contentRange);
}

function serve(context: common.UIAbilityContext, request: WebResourceRequest): WebResourceResponse | null {
  const url = request.getRequestUrl();
  if (url.startsWith('blob:' + ORIGIN + '/')) return null;
  if (!url.startsWith(ORIGIN + '/')) return emptyResponse(403, 'Forbidden');
  const method = request.getRequestMethod();
  if (method !== 'GET' && method !== 'HEAD') return emptyResponse(405, 'Method Not Allowed');
  const rawPath = url.slice(ORIGIN.length + 1).split(/[?#]/)[0];
  let parts: string[];
  try {
    parts = rawPath.split('/').map((part: string): string => decodeURIComponent(part));
  } catch (error) {
    return emptyResponse(403, 'Forbidden');
  }
  if (parts.some((part: string): boolean => !part || part === '.' || part === '..' ||
    part.includes('/') || part.includes('\\') || /[\u0000-\u001f\u007f]/.test(part))) {
    return emptyResponse(403, 'Forbidden');
  }
  const path = parts.join('/');
  const mime = MIME_TYPES.get(path.slice(path.lastIndexOf('.') + 1).toLowerCase());
  if (!mime) return emptyResponse(404, 'Not Found');
  let data: Uint8Array;
  try {
    data = context.resourceManager.getRawFileContentSync('web/' + path);
  } catch (error) {
    return emptyResponse(404, 'Not Found');
  }
  const total = data.byteLength;
  const range = request.getRequestHeader().find((header: Header): boolean => header.headerKey.toLowerCase() === 'range');
  if (range) {
    const bounds = parseByteRange(range.headerValue, total);
    if (!bounds) return emptyResponse(416, 'Range Not Satisfiable', 'bytes */' + total);
    const length = bounds.end - bounds.start + 1;
    const chunk = method === 'HEAD' ? new ArrayBuffer(0) :
      data.buffer.slice(data.byteOffset + bounds.start, data.byteOffset + bounds.end + 1);
    return response(206, 'Partial Content', mime, chunk, length, 'bytes ' + bounds.start + '-' + bounds.end + '/' + total);
  }
  const body = method === 'HEAD' ? new ArrayBuffer(0) :
    data.buffer.slice(data.byteOffset, data.byteOffset + total);
  return response(200, 'OK', mime, body, total);
}

class ExportBridge {
  private busy: boolean = false;
  private getContext: () => common.UIAbilityContext;

  constructor(context: () => common.UIAbilityContext) {
    this.getContext = context;
  }

  save(filename: string, content: string, mimeType: string): void {
    const report = /^earcraft-report-[0-9]{8}\.json$/.test(filename) && mimeType.startsWith('application/json');
    const subtitles = filename.endsWith('.srt') && !/[/\\\u0000-\u001f\u007f]/.test(filename) &&
      (mimeType.startsWith('text/plain') || mimeType.startsWith('application/x-subrip'));
    if (!this.busy && (report || subtitles)) this.saveDocument(filename, content);
  }

  private async saveDocument(filename: string, content: string): Promise<void> {
    this.busy = true;
    try {
      const options = new picker.DocumentSaveOptions();
      options.newFileNames = [filename];
      const uris = await new picker.DocumentViewPicker(this.getContext()).save(options);
      if (uris.length === 0) return;
      const file = await fileIo.open(uris[0], fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC);
      try {
        await fileIo.write(file.fd, content);
      } finally {
        await fileIo.close(file);
      }
      promptAction.showToast({ message: '文件已保存' });
    } catch (error) {
      console.error('EarCraft export: ' + (error as BusinessError).code);
      promptAction.showToast({ message: '文件未保存' });
    } finally {
      this.busy = false;
    }
  }
}

@Entry
@Component
struct Index {
  private controller: webview.WebviewController = new webview.WebviewController();
  private exportBridge: ExportBridge = new ExportBridge((): common.UIAbilityContext => this.abilityContext());

  private abilityContext(): common.UIAbilityContext {
    return getContext(this) as common.UIAbilityContext;
  }

  private async selectFile(event: OnShowFileSelectorEvent): Promise<void> {
    let uris: string[] = [];
    try {
      const options = new picker.DocumentSelectOptions();
      options.maxSelectNumber = 1;
      const types = event.fileSelector.getAcceptType().join(',').toLowerCase();
      const isMedia = types.includes('audio/') || types.includes('video/') || types.includes('.wav');
      options.fileSuffixFilters = isMedia
        ? ['媒体文件|.wav,.flac,.mp3,.m4a,.ogg,.webm,.mp4']
        : ['字幕文件|.srt,.vtt'];
      uris = await new picker.DocumentViewPicker(this.abilityContext()).select(options);
    } catch (error) {
      console.info('EarCraft picker: ' + (error as BusinessError).code);
    } finally {
      if (uris.length > 0) event.result.handleFileList(uris);
      else event.result.handleFileList([]);
    }
  }

  build() {
    Column() {
      Web({ src: ORIGIN + '/index.html', controller: this.controller })
        .javaScriptAccess(true)
        .domStorageAccess(true)
        .databaseAccess(true)
        .fileAccess(true)
        .mediaPlayGestureAccess(false)
        .javaScriptProxy({ object: this.exportBridge, name: 'EarCraftFiles', methodList: ['save'],
          controller: this.controller })
        .onInterceptRequest((event) => {
          if (!event) return null;
          return serve(this.abilityContext(), event.request);
        })
        .onLoadIntercept((event) => {
          if (!event) return false;
          const request = event.data;
          return request.isMainFrame() && !request.getRequestUrl().startsWith(ORIGIN + '/');
        })
        .onShowFileSelector((event) => {
          if (!event) return false;
          this.selectFile(event);
          return true;
        })
        .width('100%')
        .height('100%')
    }
    .width('100%')
    .height('100%')
  }
}
