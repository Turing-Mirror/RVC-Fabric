// @vitest-environment happy-dom
import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { ErrorNote, InlineRowError, useErrorNotice } from "./ErrorNote";
import { mount, tick, type Mounted } from "../test/dom";
import { setTLocale, t } from "../i18n/t";
let view: Mounted | undefined;
afterEach(() => { view?.unmount(); view = undefined; });
it("shows a failed action in place and keeps the original error", async () => {
  setTLocale("zh-CN");
  const run = vi.fn().mockRejectedValue(new Error("window unavailable"));
  view = mount(<ErrorNote localOnly text="original raw evidence" extraAction={{ label: "Action", run }} />);
  await act(async () => {
    [...view!.container.querySelectorAll("button")].find(button => button.textContent === "Action")!.click();
  });
  await tick();
  expect(run).toHaveBeenCalledTimes(1);
  expect(view.container.textContent).toContain("未能");
  expect(view.container.textContent).not.toContain(t("diag.cause.unknown"));
  expect(view.container.textContent).not.toContain("window unavailable");
  // Shared ErrorNote displays the failed-action message next to this card.
  expect(view.container.querySelector('[role="status"], [role="alert"]')).not.toBeNull();
});
it("renders a compact row error and opens details in a dialog", async () => {
  setTLocale("zh-CN");
  view = mount(<InlineRowError localOnly text="HTTP 503 Service Unavailable" feature="store" />);
  expect(view.container.querySelector('[role="alert"]')?.textContent).toContain(t("s.errCommunityUnavailable"));
  const detailBtn = view.container.querySelector("button");
  expect(detailBtn).not.toBeNull();
  act(() => detailBtn!.click());
  const dialog = document.body.querySelector('[role="dialog"]');
  expect(dialog?.textContent).toContain(t("diag.step.wait"));
  const showRawBtn = [...dialog!.querySelectorAll("button")].find(b => b.textContent === "查看详情");
  expect(showRawBtn).toBeDefined();
  act(() => showRawBtn!.click());
  expect(dialog?.textContent).toContain("HTTP 503 Service Unavailable");
});
it("replaces persistent error notices in place when sharing a key", () => {
  setTLocale("zh-CN");
  function Trigger() {
    const { report } = useErrorNotice();
    return (
      <>
        <button type="button" onClick={() => report({ key: "refresh", text: "HTTP 503", feature: "store" })}>first</button>
        <button type="button" onClick={() => report({ key: "refresh", text: "HTTP 502", feature: "store" })}>second</button>
      </>
    );
  }
  view = mount(<Trigger />);
  const [first, second] = [...view.container.querySelectorAll("button")];
  act(() => first.click());
  act(() => second.click());
  expect(view.container.querySelectorAll(".notice-card:not(.notice-out)")).toHaveLength(1);
});
