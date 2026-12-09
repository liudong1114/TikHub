// Generate ready-to-paste AI Agent installation prompts for GitHub repos

export function buildAiInstallPrompt(repo) {
  const name = repo.full_name || "";
  const url = repo.html_url || `https://github.com/${name}`;
  const lang = repo.language || "未知";
  const summary = (repo.ai_readme_zh && repo.ai_readme_zh.summary) || repo.ai_summary || repo.description || "";
  const quickstart = (repo.ai_readme_zh && repo.ai_readme_zh.quickstart) || "";

  const lines = [
    `请帮我在本地安装并配置 GitHub 开源项目：${name}`,
    `仓库地址：${url}`,
    summary ? `项目简介：${summary}` : "",
    `主要技术栈：${lang}`,
    quickstart ? `README 参考启动/安装说明：\n${quickstart}` : "",
    "",
    "请按以下步骤操作：",
    "1. 先检查我当前电脑的环境依赖是否满足，如缺少工具或运行库请告诉我或协助安装；",
    "2. 选择合适的方式安装/克隆并跑通这个项目（如需要下载到合适目录，不要弄乱当前项目）；",
    "3. 如果需要 API Key、Token 或额外配置，请明确列出需要我填写什么及放在哪里；",
    "4. 安装完成后做一个最小验证，确认它已经能正常运行再告诉我怎么开始使用。",
  ].filter((line) => line !== "");

  return lines.join("\n");
}

export async function copyText(text) {
  let copied = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      copied = true;
    }
  } catch (_) {
    copied = false;
  }

  if (!copied) {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      copied = document.execCommand("copy");
      ta.remove();
    } catch (_) {
      copied = false;
    }
  }
  return copied;
}

export async function copyAiInstallPrompt(repo, onToast) {
  const promptText = buildAiInstallPrompt(repo);
  const copied = await copyText(promptText);

  if (onToast) {
    onToast(
      copied
        ? "已复制「AI 安装指令」，直接粘贴给你的 AI 助手即可"
        : "复制失败，请手动复制仓库链接"
    );
  }
  return copied;
}
