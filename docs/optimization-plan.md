# 改造说明：image-meta-scrub

## 改造目标

把四个独立的图片/文本元数据清理项目合并为一个可发布的批处理工具，统一命令入口、验证口径和报告格式。

## 合并内容

| 上游项目 | 合并后的能力 |
|---|---|
| PyModel/watermark-remover | 作为图片元数据清理方向的合并来源；本成品聚焦图片，未移植其独立文本 Unicode 清理功能 |
| nevertoday/xxd-strip-ai-meta | 批量目录处理、像素一致验证、逐文件结果 |
| lhfer/image-fingerprint-remover | 离线清理、移除键报告 |
| davvikq/deceptive-metadata-shredder | 元数据描述、清理前后摘要 |

## 新增与改动

1. 新增无损容器级清理：
   - PNG 直接移除元数据块，不改写 `IDAT`；
   - JPEG 移除 APP1–APP15/COM，保留原始扫描数据；
   - WebP 移除 EXIF/XMP/C2PA 块并同步清除 `VP8X` 标志位。
2. 新增 `--recursive` 批量目录模式，输出保留相对路径。
3. 新增 JSON/Markdown 清理前后对比报告，包含元数据键、字节数、像素 SHA-256、状态。
4. 新增 `inspect` 命令。
5. 批量模式遇到损坏文件记录错误并继续处理。
6. 拒绝输出到输入目录内部，避免递归污染。
7. 去掉 `Image.getdata()`，改用 `tobytes()` / `frombytes()` 与 SHA-256 像素校验，消除 Pillow 弃用警告。
8. `__init__.py` 不再导入 `cli`，消除 `python -m image_meta_scrub` 的 RuntimeWarning。
9. `pyproject.toml` 为 `click` 和 `Pillow` 增加依赖上界，并提供 `dev` 可选依赖。

## 未做/限制

- 不包含上游可能提供的 C2PA 深度解析、模型推理或可见水印移除。
- BMP 清理报告中的 `removed_segments` 固定记录为 `BMP-header-metadata`，不做逐字段 BMP 头审计。
- 未对动画 WebP 单独增加测试用例。

## 验证

- `python -m pytest -q`：21 个测试通过。
- 真实 CLI 示例：对带文本元数据的 PNG 与带 EXIF/注释的 JPEG 执行批量清理，2 张图片像素均保持不变。
