# Dinuu performance on Ubuntu 24.04.4

Tested 29 December 2026 against Ubuntu Files (Nautilus 46.4). Lower values are better.

| Median measurement | Dinuu | Ubuntu Files |
|---|---:|---:|
| Launch to first listed file, 200 files | 369 ms | 716 ms |
| Launch to first listed file, 2,000 files | 380 ms | 1,629 ms |
| Process memory (PSS), 200 files | 41.7 MiB | 45.2 MiB |
| Process memory (PSS), 2,000 files | 43.4 MiB | 76.6 MiB |
| Wheel input to first repaint, 2,000 files | 24.85 ms | 46.45 ms |

The tests used isolated profiles, local sample text files and a nested Weston desktop with software rendering. Tracker indexing was unavailable. Each startup comparison used one warmup and five measured launches per application with alternating order. Timing ended when the first filename appeared in the accessibility tree. Memory was sampled 450 ms later.

The scroll test used a 1,100 × 750 window on Xwayland and 36 wheel events per application over two rounds. XDamage detected the first repaint in the file area. This measures response latency, not sustained frame rate. The tests do not measure full folder rendering, media thumbnail generation, network drives or an already running Files instance.
