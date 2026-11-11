"""Raster coordinates of the identified U100+ 1.6.0 MapSocketWriter.

WriteTrajectory divides world x/y by .05. GetCleanPoint's
global_transfarm_map_pose (0x24aaa4) swaps those axes and negates them.
WriteMap (0x244760) emits the two origin terms as metadata[2:4].
Integer metadata loses sub-cell origin precision; this is for display only.
"""
import math


def protocol_point(metadata, pixel):
    """App command axes differ from TrajectoryPose's (Y,-X) storage.

    send_map_and_traj_to_MapWriter converts trajectory (a,b) to (-b,a)
    before raster painting; app_server then negates the command's Y.
    """
    column, row = pixel
    return [round(column-metadata[2]+1), round(row-metadata[3]+1)]


def protocol_to_raster(metadata, point):
    return (metadata[2]-1+point[0], metadata[3]-1+point[1])


def raster_point(metadata, point):
    if len(metadata) != 6 or len(point) != 2 or not all(math.isfinite(v) for v in point):
        raise ValueError('Invalid map coordinates')
    return (metadata[2]-1-point[1], metadata[3]-1-point[0])


def project_navigation(metadata, trajectory, cleaning_lines):
    width, height = metadata[4:6]
    if not (0 <= metadata[2] <= width and 0 <= metadata[3] <= height):
        return None
    points = [raster_point(metadata, p) for p in trajectory]
    # Break the displayed line across out-of-map poses; never clamp a pose
    # onto an edge or invent a bridge across missing coordinates.
    inside = lambda p: 0 <= p[0] < width and 0 <= p[1] < height
    projected = [p if inside(p) else None for p in points]
    groups = []
    for group in cleaning_lines:
        segments = []
        for segment in group:
            start, end = raster_point(metadata, segment[:2]), raster_point(metadata, segment[2:])
            if inside(start) and inside(end):
                segments.append((*start, *end))
        groups.append(segments)
    return {'coordinate_model': 'u100-1.6.0-raster-v1', 'points': projected,
            'position': projected[-1] if projected else None, 'cleaning_groups': groups,
            'position_source': 'last_trajectory_point', 'origin_precision_cells': 1}
