# SwitchBot S20 map protocol (working notes)

Verified on 2026-10-23 against an S20 (`W1106000`, firmware `1.1.074.260506`) using the
app's Sweeper plugin bundle `1.0.43.0`. Everything here is SwitchBot's **internal** app
API, not the public OpenAPI. It can change without notice.

Tags: **[verified]** = exercised against the live account/device, **[bundle]** = read in
the app bundle but not yet exercised, **[open]** = unknown.

## 1. Authentication [verified]

```
POST https://account.api.switchbot.net/account/api/v1/user/login
{ "clientId": "5nnwmhmsa9xxskm14hd85lm9bm",
  "deviceInfo": {"deviceId": "<uuid>", "deviceName": "...", "model": "..."},
  "grantType": "password", "username": "...", "password": "...", "verifyCode": "" }
-> { statusCode, body: { access_token (JWT, 2 h), refresh_token (30 d), expires_in, ... } }

POST .../account/api/v1/user/userinfo            {}                      -> body.botRegion ("eu"), userID
POST .../admin/admin/api/v1/botregion/endpoint   {"botRegion": "eu"}     -> data[{name, host}]
```

Headers on every call: `authorization: <access_token>`, `uuid`, `requestid`, `appversion`,
`content-type: application/json; charset=UTF-8`.

The login also returns a `refresh_token` (30 days), but no refresh grant was accepted:
`grantType: "refresh_token"` on `/user/login` answers `2003 no this grantType`, and
`/account/api/v1/user/token/refresh` answers `2005 refreshToken is wrong` for both
`refreshToken` and `refresh_token` payload keys. The server simply logs in again with the
password when the 2 h token expires, which is what the app does. Each login registers the
`deviceInfo.deviceId`, so keep that uuid stable per installation (the client persists it).

All vacuum traffic goes to the `wonderlabs` host, for EU accounts
`https://wonderlabs.eu.api.switchbot.net`. Response envelope there is
`{resultCode: 100, data, message}` (`/sweeper/v1/taskRecord/list` returns `200`).

## 2. Device and shadow [verified]

```
POST {wonderlabs}/wonder/device/v3/getdevice         {"required_type": "All"}
  -> body.Items[{device_mac, device_name, device_detail.device_type}]
POST {wonderlabs}/device/device/v1/shadow/getByIDs   {"deviceID": mac, "propertyIDs": [1023, ...]}
  -> data: {"1023": {"value": ..., "timestamp": ms}}
POST {wonderlabs}/device/device/v1/shadow/get        {"deviceID": mac}      -> every property (179)
```

Map-related shadow properties:

| ID | Name | Value seen |
|---|---|---|
| 1023 | mapID | current map UUID |
| 1028 | s3Bucket | `prod-eu-sweeper-origin` |
| 1029 | s3Object | `Thing_{userID}_{MAC}/current_map` |
| 1031 | awsRegion | `eu-central-1` |
| 1030 | s3AuthTokenUrl | AWS IoT credentials-provider URL. Robot-only (needs the device certificate). |
| 1055 | currentMapStatus | `{mapID, mapName, resource (zip key), snapshootUrl, backup:{origin, operation}}` |
| 1081 | savedMapList | list of the same shape |
| 1038 | allCleanPlan | per-room clean modes keyed by mapID |
| 1037 | markersChanged | timestamp |
| 1022 | currentPose | `"[x, y, theta]"` string |
| 1111 | picUploadDir | `Thing_{userID}_{MAC}/task_record` |
| 1130, 1139 | (unnamed) | the robot's own 1-hour AWS credentials, usually expired. Do not rely on them. |
| 1098 | netInfo | **contains the Wi-Fi password in plain text.** Never log or commit the full shadow. |

## 3. S3 access [verified]

The app does not use the robot's credentials. It asks the cloud:

```
POST {wonderlabs}/sweeper/v1/task/getPolicy   {"deviceID": mac}
  -> { AccessKeyId, SecretAccessKey, SessionToken, Expiration (~1 h), awsRegion? }
```

These are STS credentials for role `sweeper_origin_s3_role`. They allow `GetObject` on
known keys but **not** `ListBucket`, so every key has to be constructed:

| Key | What |
|---|---|
| `{s3Object}/{mapID}/refined_map.png` | occupancy grid, 8-bit grey PNG |
| `{s3Object}/{mapID}/refined_map.json` | `{image, origin:[x,y,theta], resolution}` |
| `{s3Object}/{mapID}/mapinfo.json` | `{rotation (radians), uuid, robot_model, create_time, ...}` |
| `{s3Object}/{mapID}/labels.json` | rooms (and carpets) |
| `{s3Object}/{mapID}/markers.json` | dock, no-go, no-mop, sills, carpets, furniture |
| `{s3Object}/{mapID}/ai_objects.json` | AI obstacles (`{}` when none) |
| `{s3Object}/{mapID}/track.json` | last cleaning path |
| `Thing_{userID}_{MAC}/save_map/{mapID}_operation.zip` | current edited map, zipped |
| `Thing_{userID}_{MAC}/save_map/{mapID}_origin.zip` | map as first explored |
| `Thing_{userID}_{MAC}/save_map/{mapID}_*_snapshoot.png` | app-rendered thumbnail |
| `Thing_{userID}_{MAC}/task_record/{taskID}.zip` | per-clean package (from `taskRecord/list`) |

The zips hold `map.pgm` + `map.json` (ROS `map_server` format), `refined/map.pgm`,
`map.raw`, `hotmap.bin`, plus the same `labels.json`, `markers.json`, `mapinfo.json`.
The live `labels.json`/`markers.json` under `current_map/` were identical to the ones in
`_operation.zip`.

## 4. File formats [verified]

**Grid.** `refined_map.png` is 8-bit grey, 360x235 px for this house, 0.05 m/px.
Pixel levels: `0` wall, `254` free floor, `247` unknown. `origin` is the world
coordinate of the bottom-left pixel.

**World to pixel** (checked by rendering rooms, zones, dock and path on the grid):

```
px = (x - origin.x) / resolution
py = height - (y - origin.y) / resolution - 1
```

**labels.json**

```json
{"version": 1, "data": [
  {"id": "ROOM_001", "name": "G", "type": "polygon", "colorType": 1,
   "geometry": [x0, y0, x1, y1, ...],      // metres, flat
   "graph": [2, 4],                        // indices of neighbouring rooms in data[]
   "groundMaterial": null}
]}
```

**markers.json**

```json
{"data": [
  {"id": "COMBINED_BASE_001", "name": "COMBINED_BASE", "type": "pose",
   "geometry": [x, y, heading]},
  {"id": "PROHIBIT_000", "name": "禁行区", "type": "polygon", "rotateAngle": null,
   "geometry": [x0, y0, x1, y1, x2, y2, x3, y3]}
]}
```

Marker id prefixes: `CHARGE`, `COMBINED_BASE`, `WATER`, `HUMIDIFIER` (poses),
`PROHIBIT` (no-go), `NOWASH` (no-mop), `SILL` (name `门槛`), `CARPET`, `BLACK_CARPET`,
`FURNITURE` (has `furnitureType`, `rotateAngle`). The app numbers ids `{PREFIX}_{index:03d}`
in list order and, when saving a zone type, drops every existing entry with that type's
`name` and appends the new list.

**track.json**: `[[x, y, heading, ?, ?, pathType], ...]`. pathType `5` is the
return-to-dock leg; `8` was the bulk of a clean, `6` = pile-on, `0` default.

## 5. Map list and edit endpoints

All `POST {wonderlabs}...` with JSON bodies.

| Endpoint | Body | Notes |
|---|---|---|
| `/sweeper/v1/map/listMapv2` [verified] | `{deviceID}` | saved maps with zip/snapshot keys, `isCurrent`, `backup` |
| `/sweeper/v1/map/updateMap` [verified for `label` and `marker`] | `{deviceID, target: "label" \| "marker", data: "<whole labels/markers JSON as a string>", mapID}` | **The edit primitive.** Rename rooms (target `label`), set no-go/no-mop/sill/carpet/furniture (target `marker`). Response `{resultCode: 100, data: {uploadUrl, roomMapInfo: []}}`; `uploadUrl` is a presigned PUT for `save_map/{mapID}_operation_snapshoot.png` which the app uses for its thumbnail (optional). A room rename on 2026-10-23 was visible in the live `current_map/{mapID}/labels.json` within 10 s; a no-go zone added and removed the same day through target `marker` round-tripped identically (ids renumbered `PROHIBIT_000..`, name `禁行区`). The cloud rewrites the loose files and the `_operation.zip` about 2 s after the call and the map md5 in `listMapv2` changes. |
| `/sweeper/v1/map/roomMergeOrDivision` [verified] | merge: `{deviceID, mapID, version: 2, operation: "merge", roomMergeList: ["ROOM_004", "ROOM_009"]}`; split: `{deviceID, mapID, version: 2, operation: "division", divisionCroodsDict: {id: "ROOM_004", A: [x, y], B: [x, y]}}` | Response `{splitResult: "<labels JSON>", uploadUrl}`. Geometry is computed cloud/robot side. `A`/`B` are the two points where the user's line crosses the room outline, in metres (the app extends the stroke to the outline first). Observed 2026-10-23 on a 1.7 x 1.9 m room: the split kept the original id for one half and renamed it `H`, and gave the other half a new id `ROOM_009` with the old name `F`; merging the two returned a single `ROOM_004` named `F` whose outline matched the original to within 1 cm. Failures come back with `resultCode != 100` and `data.errorInfo`: `4`/`5` piece too small, `6`/`7` line not inside the room, `8` rooms not adjacent, `10` area too small. The app also has `operation: "repartition"` (re-run automatic segmentation); not implemented here. After a merge or split the app deletes per-room schedules for the map and resets the per-room clean plan (property 1038); this tool does neither. |
| `/sweeper/v1/map/editListMap` [bundle] | `{deviceID, mapID, mapName, favorite}` | rename a saved map |
| `/sweeper/v1/map/saveListMapv2` [bundle] | `{deviceID, mapID, mapName}` -> `{putUrl}` | save current map to the list |
| `/sweeper/v1/map/saveAsListMap` [bundle] | same | save as a new entry |
| `/sweeper/v1/map/loadListMap` [bundle] | `{deviceID, mapID}` -> `{putUrl}` | switch to / restore a saved map; robot relocalises, app waits up to 70 s |
| `/sweeper/v1/map/deleteListMap` [bundle] | `{deviceID, mapList: [mapID]}` | delete |
| `/sweeper/v1/map/backupMap` [bundle] | `{deviceID, mapID}` -> `{putUrl}` | manual backup |
| `/sweeper/v1/map/getUploadSnapshootUrl` [bundle] | `{deviceID, mapID}` -> `{putUrl}` | re-upload the thumbnail |
| `/sweeper/v1/taskRecord/list` [verified] | `{deviceID, pageNum, pageSize}` | clean history with zip keys |
| `/sweeper/v1/map/getTrackPose` [bundle] | `{deviceID, taskID}` | path of one clean |

Function invokes go through `POST {wonderlabs}/command/cmd/api/v1/func/invoke` with
`{deviceID, functionID, params: {"0": ...}}`:

| ID | Name | Params |
|---|---|---|
| 1031 | setMapRotation [verified] | `{0: radians}`; app only sends multiples of pi/2. Display-only: `mapinfo.json.rotation` changes, the raster, origin and polygons do not, and the map md5 in `listMapv2` stays the same. Rotating to 90 and back to 0 was clean. |
| 1030 | resetMap | **destructive**, never call casually |
| 1006 / 1007 | updateMapInfo label / marker | defined, no app call sites; probably invoked server-side after `updateMap` |

## 6. Open questions

- ~~Does `updateMap` with `target: "label"` accept changed `geometry`?~~ Resolved [verified
  2026-10-23]: yes. A polygon vertex moved by 5 cm came back exactly as sent, other rooms
  untouched, and pushing the backed-up file restored it exactly. So room outlines are
  editable by hand and a labels backup restores room shapes after merges and splits. Whether
  the robot copes with hand-drawn outlines that disagree with its grid is untested.
- ~~Coordinate space of the split line~~ Resolved [bundle]: `getRoomCroodsDict` runs the
  canvas points through `transformCoordinateReversal` (pixel to world) before sending, so
  `A`/`B` are `[x, y]` in metres, the same space as `labels.json`. Zone polygons saved via
  `updateMap` go through the same conversion.
- How quickly the robot picks up an `updateMap` change, and whether `1037 markersChanged` ticks.
- The LAN transport (function 1021 `enableLocalCommunication` -> `http://{ip}:{port}/thing_model/func_request`, `Auth: MD5(body + token)`) is unexplored.

## 7. Tools in this repo

- `tools/dump_map.py` logs in, reads the shadow, gets S3 credentials and downloads every map file into `map_dump/`.
- `tools/fetch_bundle.py` downloads the Sweeper plugin bundle into `rn_bundle/` and prints code around search terms.
- `tools/render_map.py` renders a dumped map to `map_dump/render.png` from the raw files.

`map_dump/` and `rn_bundle/` are gitignored. `map_dump/shadow.json` is redacted but still
describes your home. Do not commit it.
