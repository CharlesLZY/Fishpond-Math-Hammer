# Battleplan map maintenance

For Event Companion PDF extraction or recurring map updates, read
[the update-11e-maps skill](.github/skills/update-11e-maps/SKILL.md)
and [the pipeline guide](tools/CLEAN_MAP_PIPELINE.md) first.

Use `tools\update_map_assets.py` rather than ad hoc raster cleanup or manual
lists of map numbers. It compares against the recorded release, stages changes,
validates complete and centrally symmetric terrain, and protects unchanged files.

The Git repository root is `fishpond-mathhammer` and contains the app and
`tools`. The parent `Warhammer` workspace holds PDFs, extracted images in
`WH40k-11e-terrain-layout`, and release state and archived PDFs in
`out\map-pipeline`.

Run pipeline commands from the repository root, passing `--root ..` before
the subcommand to select the parent data workspace:

```powershell
python tools\update_map_assets.py --root .. verify
```

Older examples in the skill and pipeline guide assume `tools` lives in the
parent workspace; adjust their tool paths to the repository's `tools` directory.
Do not move or reinitialize release state to compensate for the tools' location.

Committing this repository can save the tools, but not the parent workspace's
extracted images, archived PDFs or release state. Preserve the whole workspace.
Do not commit, push, or deploy unless the current user request authorizes it.
