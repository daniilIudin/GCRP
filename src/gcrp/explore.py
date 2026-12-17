"""Views of saved sources. Never change the probabilities or rerun a fit."""
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pyarrow.parquet as pq

from .chart_guide import SCATTER_PLOTS, DISTRIBUTIONS, scatter_figure

PLOT_LIMIT = 20_000


def sources(folder, membership_file, columns, member_columns):
    folder = Path(folder)
    normal = pq.ParquetFile(folder/"normalized.parquet")
    base = normal.read(columns=["source_id", *(k for k in columns if k in normal.schema_arrow.names)]).to_pandas()
    # Source IDs must never go through JavaScript as numbers (loss above 2**53).
    base["source_id"] = base.source_id.astype(str)
    if membership_file and member_columns:
        table = pq.ParquetFile(folder/membership_file)
        members = table.read(columns=["source_id", *(k for k in member_columns if k in table.schema_arrow.names)]).to_pandas()
        members["source_id"] = members.source_id.astype(str)
        base = base.merge(members, on="source_id", how="left", validate="one_to_one")
    return base


def chart_columns(titles):
    columns = {"radius_deg"}
    for title in titles:
        if title in SCATTER_PLOTS:
            x, y, _ = SCATTER_PLOTS[title]
            columns.add(y)
            columns.update(("phot_bp_mean_mag", "phot_rp_mean_mag") if x == "BP−RP" else (x,))
        elif title in DISTRIBUTIONS:
            columns.add(DISTRIBUTIONS[title][0])
    return tuple(sorted(columns))


def chart_data(frame, columns):
    for field in columns:
        if field not in frame:
            frame[field] = np.nan
    if "phot_bp_mean_mag" in columns:
        frame["BP−RP"] = frame.phot_bp_mean_mag - frame.phot_rp_mean_mag
    return frame


def filtered(frame, cutoff):
    """None means the complete field, 0 means only sources with a score."""
    if cutoff is None:
        return frame
    return frame[frame.p_member.between(cutoff / 100, 1)]


def sample_points(frame, title, selected=None, limit=PLOT_LIMIT):
    x, y, _ = SCATTER_PLOTS[title]
    valid = frame[np.isfinite(frame[x]) & np.isfinite(frame[y])]
    count = len(valid)
    if count <= limit:
        return valid, count
    sample = valid.sample(limit, random_state=42)
    if selected and not sample.source_id.eq(selected).any():
        found = valid[valid.source_id.eq(selected)]
        if not found.empty:
            sample = pd.concat([sample.iloc[:-1], found.iloc[:1]])
    return sample, count


def paired_samples(data, after, title, selected, limit=PLOT_LIMIT):
    # Keep the very same points on both panels so filtering cannot create new stars.
    original, full = sample_points(data, title, selected, limit)
    x, y, _ = SCATTER_PLOTS[title]
    accepted = after[np.isfinite(after[x]) & np.isfinite(after[y])]
    shown = original[original.index.isin(accepted.index)]
    if shown.empty and not accepted.empty:
        # A tiny subgroup may be absent from the visual sample. Put an example
        # in both panels and keep the selected source, if any, in the first one.
        extra = accepted.iloc[:1]
        keep = original[original.source_id != selected].index[0]
        original = pd.concat([original.drop(index=keep),extra])
        shown = extra
    return [(original, full), (shown, len(accepted))]


def axis_limits(samples, title):
    x, y, reverse = SCATTER_PLOTS[title]
    def limits(name):
        bounds = [v for data in samples if not data.empty for v in (data[name].min(), data[name].max())]
        if not bounds:
            return None
        low, high = min(bounds), max(bounds)
        pad = .05 * (high-low) if low != high else max(abs(low)*.05, .01)
        return [low-pad, high+pad]
    yrange = limits(y)
    return limits(x), yrange[::-1] if reverse and yrange else yrange


def point_figure(points, title, color, selected, limits=None):
    x, y, _ = SCATTER_PLOTS[title]
    missing = points[color].isna() if color else pd.Series(False, index=points.index)
    marked = points[points.source_id == selected] if selected else points.iloc[:0]
    base = points[~missing]
    figure = scatter_figure(base, title, color if not base.empty else None)
    # Pass IDs explicitly. Reconstructing IDs by point index breaks for multiple traces.
    tip = "Gaia %{customdata[0]}<br>%{x:.4g} · %{y:.4g}"
    if color == "p_member":
        tip += "<br>Членство · %{marker.color:.1%}"
    elif color == "radius_deg":
        tip += "<br>Радиус · %{marker.color:.4g}°"
    figure.update_traces(customdata=base[["source_id"]].to_numpy(), marker_size=4,
                         hovertemplate=tip+"<extra></extra>",
                         unselected=dict(marker=dict(opacity=.65)))
    if missing.any():
        other = points[missing]
        figure.add_trace(go.Scattergl(x=other[x], y=other[y], mode="markers",
            customdata=other[["source_id"]].to_numpy(), showlegend=False,
            marker=dict(color="#9ba9bd", opacity=.55, size=4),
            hovertemplate="Gaia %{customdata[0]}<br>Нет оценки<extra></extra>"))
    if not marked.empty:
        figure.add_trace(go.Scattergl(x=marked[x], y=marked[y], mode="markers",
            customdata=marked[["source_id"]].to_numpy(), showlegend=False,
            marker=dict(color="#ffcf54", size=15, symbol="circle-open", line=dict(width=3)),
            hovertemplate="Выбрана Gaia %{customdata[0]}<extra></extra>"))
    if limits:
        figure.update_xaxes(range=limits[0], autorange=False)
        figure.update_yaxes(range=limits[1], autorange=False)
    if color:
        figure.update_coloraxes(colorbar=dict(tickvals=[0,.5,1] if color=="p_member" else None, tickangle=0))
    if x == "x_deg":
        if limits is None:
            # Explicit ranges prevent Plotly padding from shrinking the map on phones.
            limits = axis_limits([points], title)
            figure.update_xaxes(range=limits[0], autorange=False)
            figure.update_yaxes(range=limits[1], autorange=False)
        figure.update_xaxes(constrain="domain")
        figure.update_yaxes(scaleanchor="x", scaleratio=1, constrain="domain")
    figure.update_layout(clickmode="event+select", dragmode="zoom")
    return figure, not marked.empty


def picked_id(points, displayed):
    if not points:
        return None
    custom = points[-1].get("customdata")
    if isinstance(custom, (tuple, list)) and custom:
        custom = custom[0]
    return custom if isinstance(custom, str) and custom in displayed else None


def histogram_figure(groups, field, axis, bins, *, fraction=False):
    values = []
    for name, data in groups:
        numbers = np.asarray(data[field], float)
        values.append((name, numbers[np.isfinite(numbers)]))
    if not any(len(v) for _, v in values):
        return None
    edges = np.histogram_bin_edges(np.concatenate([v for _, v in values]), bins=bins)
    fig = go.Figure()
    for name, v in values:
        if not len(v):
            continue
        counts = np.histogram(v, bins=edges)[0]
        heights = counts/len(v) if fraction else counts
        fig.add_bar(x=(edges[1:]+edges[:-1])/2, y=heights, width=np.diff(edges),
                    name=name, opacity=.68 if len(groups)>1 else 1,
                    customdata=np.c_[edges[:-1],edges[1:],counts],
                    hovertemplate="%{customdata[0]:.4g}…%{customdata[1]:.4g}<br>Звёзд · %{customdata[2]:.0f}"
                                  + ("<br>%{y:.2%}" if fraction else "") + "<extra>%{fullData.name}</extra>")
    fig.update_layout(xaxis_title=axis, yaxis_title="Доля звёзд" if fraction else "Число звёзд",
                      barmode="overlay", showlegend=len(groups)>1, margin=dict(t=16),
                      legend=dict(orientation="h", y=-.24))
    if fraction:
        fig.update_yaxes(tickformat=".1%")
    return fig


def ring_density(frame, profile):
    edges = np.r_[profile.inner_arcmin.iloc[0], profile.outer_arcmin.to_numpy()]
    area = profile.area_arcmin2.to_numpy(float)
    if np.any(np.diff(edges) <= 0) or not np.all(np.isfinite(area) & (area>0)):
        raise ValueError("Некорректные границы или площади колец.")
    n = np.histogram(frame.radius_deg.to_numpy(float)*60, bins=edges)[0]
    return n / area


def density_figure(groups):
    fig = go.Figure()
    for label, frame, profile in groups:
        fig.add_scatter(x=profile.outer_arcmin, y=ring_density(frame, profile),
                        name=label, mode="lines+markers")
    fig.update_layout(xaxis_title="Внешний радиус кольца, ′", yaxis_title="Звёзд на 1 кв. угл. мин.",
                      legend=dict(orientation="h", y=-.24), margin=dict(t=16))
    return fig
