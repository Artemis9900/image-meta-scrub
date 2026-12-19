# image-meta-scrub

离线批量清理图片元数据，并在清理前后验证解码像素完全一致。合并了四个上游项目的用途：元数据剥离、隐藏文本标记检查、图片指纹清理和清理对比报告。

## 功能

- 支持 JPEG、PNG、BMP、WebP，单文件或目录批量处理；目录模式可递归并保留相对目录结构。
- 无损清理策略：
  - PNG：移除 `tEXt`、`zTXt`、`iTXt`、`eXIf`、`tIME`、`caBX` 元数据块，不改写 `IDAT` 像素数据。
  - JPEG：移除 `APP1`–`APP15` 与 `COM` 段，保留原始扫描数据（SOS 之后字节不变）。
  - WebP：移除 `EXIF`、`XMP `、`C2PA` RIFF 块，并清除 `VP8X` 中对应的 EXIF/XMP 标志位。
  - BMP：用 Pillow 解码后重存为无附加元数据的位图。
- 每张图片输出清理前后元数据键、字节数、像素 SHA-256 和 `pixels_unchanged` 验证结果。
- 支持 JSON 或 Markdown 对比报告（`--report`）。
- `inspect` 可在不修改文件的情况下查看格式、尺寸、元数据键和像素哈希。
- 批量处理遇到坏文件会记录错误并继续处理其余文件。

## 安装

```bash
python -m pip install .
# 开发与测试
python -m pip install -e ".[dev]"
```

依赖上界：`click>=8.1,<9`、`Pillow>=10.0,<14`。安装后命令为 `image-meta-scrub`，也可以使用 `python -m image_meta_scrub`。

## 使用示例（真实运行输出）

准备带文本元数据的 PNG 和带 EXIF/注释的 JPEG，放在 `examples/input`：

```bash
python -m image_meta_scrub inspect examples/input/photo.png
```

```text
{
  "path": "examples\\input\\photo.png",
  "format": "PNG",
  "size": [
    12,
    8
  ],
  "mode": "RGB",
  "bytes": 153,
  "metadata_keys": [
    "Comment",
    "Description"
  ],
  "pixel_sha256": "e958393c3af0d297cad5c8595ee84fd99b9cf53b946cfdbe5e44a7a5fdbe796a"
}
```

批量清理并生成 JSON 报告：

```bash
python -m image_meta_scrub clean examples/input -o examples/out --recursive --report examples/out/report.json
```

```text
Processed 2 image(s): 2 ok, 0 failed
Pixels unchanged: yes
Metadata fields removed: 4
OK photo.jpg: JPEG 16x12, pixels=unchanged, removed=comment, exif, bytes=739->634
OK photo.png: PNG 12x8, pixels=unchanged, removed=Comment, Description, bytes=153->78
```

把 `--report` 换成 `.md` 后缀可输出 Markdown 对比表：

```bash
python -m image_meta_scrub clean examples/input -o examples/out --recursive --report examples/out/report.md
```

## 与上游项目的关系

本仓库是独立重写与功能合并，不是任何上游项目的官方仓库，未复制上游源码。上游许可证均为 MIT，版权归各上游作者所有：

- [PyModel/watermark-remover](https://github.com/PyModel/watermark-remover)（MIT）：图片元数据清理方向的合并来源；本成品聚焦图片，未移植其独立文本 Unicode 清理功能。
- [nevertoday/xxd-strip-ai-meta](https://github.com/nevertoday/xxd-strip-ai-meta)（MIT）：批量图片元数据剥离与像素比对。
- [lhfer/image-fingerprint-remover](https://github.com/lhfer/image-fingerprint-remover)（MIT）：离线元数据清理与移除键报告。
- [davvikq/deceptive-metadata-shredder](https://github.com/davvikq/deceptive-metadata-shredder)（MIT）：元数据描述与粉碎流程。

本实现的 MIT 许可证见 [LICENSE](LICENSE)。

## 限制说明

- 只处理 JPEG、PNG、BMP、WebP；GIF、TIFF、HEIC、AVIF、PDF 等格式会报错。
- JPEG 保留 `APP0`/JFIF 结构段；PNG 保留 `iCCP`、`gAMA`、`cHRM` 等颜色解释块，不把它们当作溯源元数据删除。需要移除 ICC 配置时应使用专门的色彩管理工具。
- WebP 仅对常见静态/容器块做了测试；多帧动画 WebP 未单独覆盖。C2PA 仅按已知容器块/段移除，不做签名验证。
- 不处理可见水印、频域水印、隐写内容或像素级 AI 指纹。
- 批量输出目录必须在输入目录之外，避免把输出再次当作输入。
- 像素不变验证比较 Pillow 解码后的像素字节（P 模式同时比较调色板），不代表经过 ICC 色彩管理后的视觉渲染完全一致。

## 开发与测试

```bash
python -m pytest -q
```

实测结果：`21 passed`。
