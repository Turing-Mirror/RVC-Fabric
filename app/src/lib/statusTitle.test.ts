import { expect, it } from "vitest";
import { tStatic } from "../i18n";
import { statusTitle } from "./engine";

it("reports the engine as ready only when its resources are downloaded", () => {
  expect(statusTitle({ state: "idle", worker_alive: true, engine_core_ready: true })).toBe(tStatic("dock.engineReady"));
  expect(statusTitle({ state: "idle", worker_alive: true })).toBe(tStatic("dock.engineReady"));
  expect(statusTitle({ state: "idle", worker_alive: true, engine_core_ready: false })).toBe(tStatic("dock.engineCoreMissing"));
  expect(statusTitle({ state: "idle", worker_alive: false, engine_core_ready: false })).toBe(tStatic("dock.engineCoreMissing"));
});
