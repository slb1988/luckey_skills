# 冲突解决参考

## 主库 pull --rebase 冲突

```bash
git status                  # 查看冲突文件
# 手动编辑，解决 <<<< ==== >>>> 标记
git add <冲突文件>
git rebase --continue       # 或 git rebase --abort 放弃
```

## submodule --remote --merge 冲突

```bash
cd <repo_root>/<submodule路径>
git status
git add <冲突文件>
git merge --continue
```

## 同一位置追加内容时的合并冲突

- 共享技能仅保留 Markdown。不同场景的排障细节放到各自的 references，入口按主题链接。
- 项目子目录技能的同步块可能共用同一行闭合标签。保留不同约束时，逐块核对起止标签是否配对。
- 索引两侧新增的独立条目都保留。若结论冲突，先核实适用版本、环境和来源，再标明区别。

## 常见 pull 失败原因

| 错误关键词 | 原因 | 手动解决 |
|-----------|------|---------| 
| `CONFLICT` / `conflict` | rebase 冲突 | 见上方「rebase 冲突」 |
| `rejected` | 本地有远端没有的 commit | `git push` 先推送，或 `git pull --no-rebase` |
| `no such remote` | remote 未配置 | `git remote add origin <url>` |
| `Authentication failed` | 认证失败 | 检查 SSH key 或 token |
