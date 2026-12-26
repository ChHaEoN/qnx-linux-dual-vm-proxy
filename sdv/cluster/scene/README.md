# sdv/cluster/scene: the street scene of the instrument cluster

The middle of the cluster's picture: the road ahead, the car itself, the other road users, the buildings, the planned path, the
navigation card and the speed-limit sign. It is the second, richer drawing of what the CPU renderer draws, for a GPU. What goes in is
a QCQ1 view (`../QM-FEED.md`, read by `../cl_qm.c`), a QCM1 map pack (`../cl_map.c`) and the layout; what comes out is pixels, into
whatever framebuffer is bound. There is no window, no socket and no clock in it; the program round it, qnx-cluster-scene, has them (The
program, and the layer above).

    Scene::create()                 once, on a current OpenGL ES 3.0 context
    set_map(&map)                   when the pack changes
    draw(qm, layout, extras, w, h)  a frame: qm brought to the frame's time by cl_qm_step and cl_qm_tick

| file | what it is |
|---|---|
| `scene.hpp` | The interface, plain C++17: `Scene`, the layout, the looks, and the report of what a frame drew (counts and screen boxes). |
| `scene.cpp` | The frame: the places and looks from the view, the lists written into fixed buffers, the draws. |
| `scene_geom.hpp`, `scene_geom.cpp` | The pack into vertices: the lines, the buildings with their roofs, both in tiles, and the road as a distance field. |
| `scene_mesh.hpp`, `scene_mesh.cpp` | The shapes: other cars, a truck, a bus, a motorbike and a bicycle with their riders, a person, a block, a traffic light. Built from numbers in the source; no model file. |
| `scene_car.hpp`, `scene_car.cpp` | The car itself: the CPU renderer's own two pictures, out of the same `../cl_car_ego.h`. |
| `scene_shaders.hpp` | The GLSL ES 3.00. |
| `scene_ui.hpp`, `scene_ui.cpp` | The flat parts: text, boxes, outlines, strokes, and the glyph atlas. |
| `scene_font.hpp`, `scenefont.py`, `fonts/` | The glyphs, their tool, and Inter's outlines with their licence (SIL Open Font License 1.1). The tool reads outlines with the dials' font tool `clfont.py`, from `sdv/cluster` or the folder `SDV_CLFONT_DIR` names; a build does not need it. |
| `scene_app.hpp`, `scene_app.cpp` | The program qnx-cluster-scene without its window: arguments, socket, pack, loop. |
| `scene_screen.cpp` | Its window on QNX: Screen and EGL. |
| `scene_pc.cpp` | Its window on a PC, in memory, for the tests. |
| `scene_offscreen.cpp` | The test driver for a PC: a recording and a pack in, PPM pictures and a text dump out, with EGL and no window. |
| `Makefile` | `make scene-offscreen OUT=DIR` and `make cluster-scene-pc OUT=DIR` with gcc, `make qnx-cluster-scene OUT=DIR` with the SDP; `DIR` outside the tree. |

## What is drawn

| part | from | how |
|---|---|---|
| road, lane marks | the pack | The road is every lane 3.8 m wide, gaps under 6 m between them closed. The pack has no lane width: the 3.8 m is a design value. Edges and solid lines are whole, dashed ones 3 m in 9. There is no grid on the ground. |
| buildings | the pack | Walls, floors of windows and a roof. A building with no height in the pack gets 3, 6.5, 8 or 10 m by the size of its footprint. What stands between the camera and the car is cut away. |
| the planned path | QCQ1 | A ribbon 1.9 m wide, with the next turn's arrow painted on it when the turn is 28 to 200 m away. |
| the car itself | `../cl_car_ego.h` | The picture of the settled car that the CPU renderer draws, at the same pixels, over everything that stands on the road. The program leaves it out, because qnx-cluster draws it in the window above. |
| cars, trucks, buses | QCQ1 | A shape of each class, its sides stretched to the size sent, within limits that keep it that shape. |
| bicycles, motorbikes | QCQ1 | With a rider, by one factor for all three sides: a rider is as large as a person, whatever box was sent. |
| other objects | QCQ1 | A plain block of the size sent: the feed does not say what it is, and so the picture does not either. |
| people on foot, traffic lights | `Extras` | QCQ1 carries neither. The scene can draw both, and a caller that draws the feed passes none; only the tests and previews fill them. |
| corners round objects | QCQ1 | In the autopilot layout, round each object up to about 45 m away that does not stand behind a nearer one. |
| navigation card, speed-limit sign | QCQ1 | Each part only while the feed has it. A street name too long for the card ends in an ellipsis. |
| the credit line | the pack, QCQ1 | The pack's credit while the pack is drawn, "Simulated" when the datagram says so, "Not everything shown" when its lists were cut. |

Between two datagrams the car moves on by the speed and yaw rate it last sent, and what lies round it stays where it was.

The layout is the settled one: a 1920 x 1080 design box, the CPU renderer's cameras with their pitch, its background by the same numbers
(drawn once into a texture when the scene is made), and its colours, `anim_q` 0 the
manual layout and 1000 the autopilot one. The scene keeps out of the telltale row and the status bar, which are the safety layer's;
its edges fade into the dark that the dials stand on. Another target size gets the design box in its middle.

## When something is missing

`cl_qm`'s step alone says what is fresh. The scene never shows a list, the map or the route from a datagram that is not.

| look | when | what it shows |
|---|---|---|
| live | all of it is there | the scene |
| partial | no map of this place, no object list, or no path though there is a route or the car drives itself | what is there, and a chip ASSIST VIEW LIMITED that names what is not |
| no position | datagrams come, without a position that can be used | the settled road, its lane marks thinning out 10 to 18 m ahead; ASSIST VIEW UNAVAILABLE, "The car's position is not known" |
| stale | no datagram for 500 ms | the same; ASSIST VIEW UNAVAILABLE, "The scene data has stopped" and for how long |
| absent | no datagram yet | the same; ASSIST VIEW UNAVAILABLE, "No scene data yet" |

The last three are the CPU renderer's own lost look: the cards and the sign are gone, and the road and lane marks are drawn by design,
from no data, so the picture is the same whatever the last datagram had said. An empty object list is not
a missing one.

## How a frame is built

Triangles of each shape: the car itself 2, a flat picture, another car 1120, a truck 880, a bus 562, a motorbike with its rider 2462, a bicycle with its rider
2418, a person 1140, a traffic light 316, a block 36.

The ground is one triangle over the whole picture with one texture read a pixel; it also draws the road, so there is no second layer
of road over it. Buildings are drawn twice, for depth and then for colour. The path, shadows and glows are blended over the ground,
and all text and cards are one draw. No shader loops.

Fixed sizes: 32 objects, 60 path points, 16 people, 8 lights; 900 flat shapes; 48 draws of the pack's lines and twice 48 of its
buildings; a distance field of at most 2048 x 2048 bytes; 65536 points in each of the pack's lists. A frame's buffers are made once, in
three sets, and a frame allocates nothing. A pack past the bounds is refused whole and the map counts as missing. The core is built
with no exceptions, and every call is `noexcept`.

## The program, and the layer above

    qnx-cluster-scene --bind ADDR [--peer ADDR] [--pack FILE] [--size WxH] [--software]
    qnx-cluster-scene --ends FILE [--pack FILE] [--size WxH] [--software]
    qnx-cluster --renderer v2 --scene gpu ...

Two programs and two windows. The scene's window is below; qnx-cluster's lies above it, with the safety parts and the car opaque and the
rest of the middle transparent. qnx-cluster makes no GL call, reads nothing of the scene but a count that moves, and runs the same with
no scene at all. The rules and the three shared words are in `../cl_layer.h`: the picture opens after the count has moved for 1000 ms and
is covered after 500 ms without a change, by the CPU renderer's own road with ASSIST VIEW UNAVAILABLE. The count moves only for a frame that
was posted with fresh scene data.

So the way back to the CPU renderer needs no action of the scene. With no OpenGL ES 3.0, a shader that does not compile, a first frame
that fails, or a renderer that draws with the CPU, the program ends with 3 and one line; when it is killed or stands still the count
stops. `--scene cpu` is qnx-cluster's default and is its picture without any of this; `--scene none` is that picture with no scene part.

`--peer` is a filter on the sender's address and no authentication: QCQ1 has none (`../QM-FEED.md`). `--ends FILE` gives `--bind` and
`--peer` from the file the host writes at its start; on the Pi 4 the program is started with `--ends /tmp/sdv-net`
([The feed's ends](../README.md#the-feeds-ends)).

`make cluster-scene-pc` builds the program with a window in memory. `SCENE_PC_SHOT=FILE` writes each frame as a picture, and with
`../cluster_pc.c` beside it the two run together on a PC, which is what `tests/test_sdv_cluster_layers.py` does.

## The test driver

    make -C sdv/cluster/scene scene-offscreen OUT=/tmp/scene
    /tmp/scene/scene-offscreen --rec FILE --pack FILE --shot 100 0 manual --shot 100 1000 autopilot

The recording is text, a line `MS HEX` a datagram. For each `--shot MS ANIM NAME` it writes `NAME.ppm` and prints the look, the count
and screen box of each kind, the draw calls, the triangles and the allocations. `--extras` reads lights and people, `--hide` leaves
kinds out, `--size` sets the target. Where EGL's and OpenGL ES's headers are not in the compiler's own places, `GL_CFLAGS` and
`GL_LIBS` name them. The tests are `tests/test_sdv_cluster_scene.py`.

## Limits

The two programs have run together on the Raspberry Pi 4's QNX host, started by hand with simulated values from a PC: the GPU drew the
scene, Screen blended the two windows, the picture opened, was covered when the scene's program was killed and opened again after it was
started again. This does not demonstrate the time a frame takes, the set of programs with the scene under its supervisor, or the vehicle's own
data. The tests draw the scene with a software rasteriser. Nothing in it is certified, and it carries no ASIL: it is the part of the
picture that may be lost, which is why the telltales, the speed and the warnings are not in it.
