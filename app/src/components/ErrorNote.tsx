import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Btn,
  ErrorDialog as SharedErrorDialog,
  ErrorNote as SharedErrorNote,
  useI18n as useUiI18n,
  useNotify,
  type ErrorNoteAction,
  type ErrorNoteContent,
} from "trm-ui";
import {
  actionsFor,
  contentFor,
  diagnosticOf,
  legacyDiagnostic,
  type Diagnostic,
  type Feature,
} from "../lib/diagnostics";
import { diagnosticActions, type TrainingCopy } from "../lib/diagnosticActions";

export type DiagnosticErrorInput = {
  text?: unknown;
  diagnostic?: Diagnostic | null;
  feature?: Feature;
  localOnly?: boolean;
  extraAction?: ErrorNoteAction | null;
  extraActions?: ErrorNoteAction[];
  onEditTrainingCopy?: (request: TrainingCopy) => Promise<void>;
};

export type ResolvedDiagnosticError = {
  value: Diagnostic;
  ignored: boolean;
  content: ErrorNoteContent;
  actions: ErrorNoteAction[];
};

export function resolveDiagnosticError({
  text,
  diagnostic,
  feature = "other",
  localOnly = false,
  extraAction,
  extraActions,
  onEditTrainingCopy,
}: DiagnosticErrorInput): ResolvedDiagnosticError | null {
  if (!text && !diagnostic) return null;
  const value = diagnostic ?? diagnosticOf(text) ?? legacyDiagnostic(text, feature);
  const ignored = value.code === "diag.cancelled" || value.code === "diag.recovered";
  const actions = actionsFor(value, localOnly ? {} : diagnosticActions(onEditTrainingCopy));
  if (extraActions?.length) {
    actions.unshift(...extraActions.map((a) => ({ label: a.label, run: async () => { await a.run(); } })));
  }
  if (extraAction) {
    actions.unshift({ label: extraAction.label, run: async () => { await extraAction.run(); } });
  }
  return { value, ignored, content: contentFor(value, feature), actions };
}

export function ErrorNote({
  text, diagnostic, feature = "other", error = true, localOnly = false, extraAction, extraActions, onEditTrainingCopy, className,
}: DiagnosticErrorInput & {
  compact?: boolean;
  error?: boolean;
  code?: string | null;
  className?: string;
}) {
  const resolved = useMemo(
    () => (error ? resolveDiagnosticError({ text, diagnostic, feature, localOnly, extraAction, extraActions, onEditTrainingCopy }) : null),
    [error, text, diagnostic, feature, localOnly, extraAction, extraActions, onEditTrainingCopy],
  );
  if (!text && !diagnostic) return null;
  if (!error) return <p className="m-0 mt-3 text-[12.5px] text-[var(--ink-muted)] break-all leading-relaxed whitespace-pre-wrap">{String(text ?? "")}</p>;
  if (!resolved || resolved.ignored) return null;
  return <SharedErrorNote key={resolved.value.error_id} content={resolved.content} actions={resolved.actions} className={className} />;
}

export function ErrorDialog({
  open,
  onClose,
  title,
  width,
  text,
  diagnostic,
  feature = "other",
  localOnly = false,
  extraAction,
  extraActions,
  onEditTrainingCopy,
}: DiagnosticErrorInput & {
  open: boolean;
  onClose: () => void;
  title?: string;
  width?: number;
}) {
  const resolved = useMemo(
    () => resolveDiagnosticError({ text, diagnostic, feature, localOnly, extraAction, extraActions, onEditTrainingCopy }),
    [text, diagnostic, feature, localOnly, extraAction, extraActions, onEditTrainingCopy],
  );
  const active = Boolean(open && resolved && !resolved.ignored);
  return (
    <SharedErrorDialog
      open={active}
      onClose={onClose}
      title={title}
      width={width}
      content={resolved?.content}
      actions={resolved?.actions}
    />
  );
}

/** 列表行内紧凑报错：仅在当前行显示一句摘要，点开详情按钮在弹窗查看完整 ErrorNote。 */
export function InlineRowError({
  text,
  diagnostic,
  feature = "other",
  localOnly = false,
  extraAction,
  extraActions,
  onEditTrainingCopy,
  className = "mt-1",
}: DiagnosticErrorInput & { className?: string }) {
  const { t: uiText } = useUiI18n();
  const [open, setOpen] = useState(false);
  const resolved = useMemo(
    () => resolveDiagnosticError({ text, diagnostic, feature, localOnly, extraAction, extraActions, onEditTrainingCopy }),
    [text, diagnostic, feature, localOnly, extraAction, extraActions, onEditTrainingCopy],
  );
  if (!resolved || resolved.ignored) return null;
  const summary = [resolved.content.title, resolved.content.cause].filter(Boolean).join(" ");
  return (
    <>
      <div className={`${className} flex items-baseline gap-2 flex-wrap`}>
        <p role="alert" className="m-0 text-[12.5px] text-[var(--danger-text)] leading-relaxed break-words">
          {summary}
        </p>
        <Btn text onClick={() => setOpen(true)}>{uiText("ui.errorNote.show")}</Btn>
      </div>
      <SharedErrorDialog
        open={open}
        onClose={() => setOpen(false)}
        content={resolved.content}
        actions={resolved.actions}
      />
    </>
  );
}

/** 将操作失败上报到右上角常驻错误通知；同 key 的重复失败在原位替换，不叠出多条。 */
export function useErrorNotice() {
  const notify = useNotify();
  const report = useCallback(
    (opts: DiagnosticErrorInput & { key?: string; title?: string; summary?: string; dialogTitle?: string; width?: number }) => {
      const resolved = resolveDiagnosticError(opts);
      if (!resolved || resolved.ignored) return "";
      const actions = resolved.actions.map((a) => ({
        label: a.label,
        run: async () => {
          await a.run();
          notify.closeError();
        },
      }));
      return notify.error({
        key: opts.key,
        title: opts.title,
        summary: opts.summary,
        dialogTitle: opts.dialogTitle,
        width: opts.width,
        content: resolved.content,
        actions,
      });
    },
    [notify],
  );
  return { report, dismiss: notify.dismiss, tip: notify.tip, closeError: notify.closeError };
}

/** 响应状态中的 error / diagnostic，有值时发出常驻错误通知，清空时自动收回对应通知。 */
export function useErrorNoticeEffect(
  text: unknown,
  opts: {
    key: string;
    diagnostic?: Diagnostic | null;
    feature?: Feature;
    localOnly?: boolean;
    extraAction?: ErrorNoteAction | null;
    extraActions?: ErrorNoteAction[];
    onEditTrainingCopy?: (request: TrainingCopy) => Promise<void>;
    active?: boolean;
  },
) {
  const { report, dismiss } = useErrorNotice();
  const noticeId = useRef("");
  const extraRef = useRef(opts.extraAction);
  const extrasRef = useRef(opts.extraActions);
  const editRef = useRef(opts.onEditTrainingCopy);
  extraRef.current = opts.extraAction;
  extrasRef.current = opts.extraActions;
  editRef.current = opts.onEditTrainingCopy;
  const active = opts.active ?? true;

  useEffect(() => {
    if (!active) return;
    if (!text && !opts.diagnostic) {
      if (noticeId.current) {
        dismiss(noticeId.current);
        noticeId.current = "";
      }
      return;
    }
    const id = report({
      key: opts.key,
      text,
      diagnostic: opts.diagnostic,
      feature: opts.feature,
      localOnly: opts.localOnly,
      extraAction: extraRef.current,
      extraActions: extrasRef.current,
      onEditTrainingCopy: editRef.current,
    });
    if (id) noticeId.current = id;
  }, [active, text, opts.diagnostic, opts.key, opts.feature, opts.localOnly, report, dismiss]);
}
