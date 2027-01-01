# mesh-controller

**Light, fast mesh: all your computers as one home network, for you and your AI.**

mesh-controller is the control desk. One file describes all your computers; `plan` shows what would change, `deploy` changes only
the difference, and the diagnosis watches every link. It reaches the computers by ssh. It never needs the mesh, and the mesh
goes on without it.

```bash
uv tool install mesh-controller       # or: pipx install mesh-controller
uv tool install mesh-tinc             # the engine, built for Linux on x86_64
mesh-tinc unpack                      # puts it where mesh-controller looks; starts nothing

mesh-controller check  my.family --probe  # changes nothing: is the file right, is every computer reached?
mesh-controller plan   my.family          # changes nothing: what would be done on each?
mesh-controller deploy my.family          # do it
mesh-controller web    my.family          # watch it: http://127.0.0.1:8790/
```

How to write the file, and everything else: [the manual](https://github.com/congzhangzh/mesh-release-kit/blob/main/mesh-controller/docs/MANUAL.md).
Start at the whole project: <https://github.com/congzhangzh/mesh-release-kit>

A hobby project by one person: no promise of support. Linux is what is tested most; macOS and Windows computers can take part,
but that is an experiment ([Windows](https://github.com/congzhangzh/mesh-release-kit/blob/main/mesh-controller/docs/WINDOWS.md)).

## In this folder

| Path | What |
|---|---|
| `family/` | the family file and the part that deploys (`tfam`) |
| `diag/` | the part that only looks (`tdiag`): collector, web page, terminal view, history |
| `console/` | check, plan, deploy and status in a window |
| `tools/build-dist.sh` | builds mesh-tinc for any Linux, for another processor too |

Without installing it: `python3 -m mesh_controller …` in this folder.

## Licence

GPL, version 2 or later (COPYING).
