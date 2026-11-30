import { useEffect, useState } from "react";
import { invoke } from "../lib/invoke";
import { openExternal } from "../lib/plaza";
import { Block, Btn, Group, ListItem } from "./ui";
import { t } from "../i18n/t";

/** MCP 客户端配置里使用的服务名。 */
const SERVER_NAME = "rvc-fabric";
const DOCS_URL = "https://github.com/Turing-Mirror/RVC-Fabric/blob/tm-release/docs/api-v1.md";

/** 「其他」页的 API 与 MCP：让 AI 助手调用本机已安装的音色。 */
export function ApiSection() {
  const [path, setPath] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    invoke<string | null>("api_mcp_path").then(setPath).catch(() => setPath(null));
  }, []);
  const copyConfig = async () => {
    if (!path) return;
    const config = { mcpServers: { [SERVER_NAME]: { command: path.split("\\").join("/") } } };
    await navigator.clipboard.writeText(JSON.stringify(config, null, 2));
    setCopied(true);
  };
  return (
    <Block id="more-api" title={t("api.title")}>
      <Group>
        <ListItem
          title={t("api.mcp")}
          desc={copied ? t("s.sumCopied") : path ?? t("api.mcpMissing")}
          right={<Btn disabled={!path} onClick={() => void copyConfig()}>{t("api.copyConfig")}</Btn>}
        />
        <ListItem title={t("api.tools")} desc={t("apiTools.rvc")} />
        <ListItem
          title={t("api.docs")}
          right={<Btn onClick={() => void openExternal(DOCS_URL)}>{t("s.65fc81e161")}</Btn>}
        />
      </Group>
    </Block>
  );
}
