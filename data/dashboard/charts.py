"""Chart helpers: one palette, assigned to entities in a fixed order (never by rank), thin marks,
tooltips on every mark, one y-axis per chart. Colours are the validated reference palette."""
import altair as alt
import pandas as pd

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
SEQ = "#257de0"


def color_for(domain: list[str], field: str, title: str):
    """Stable colour per entity: the domain order is fixed by the caller (e.g. first seen)."""
    return alt.Color(f"{field}:N", title=title, scale=alt.Scale(domain=domain, range=SERIES[:len(domain)]),
                     legend=alt.Legend(orient="top"))


def bars(df: pd.DataFrame, x: str, y: str, color_field: str, domain: list[str], y_title: str,
         tooltip: list[str], y_format: str = ".0%") -> alt.Chart:
    return (alt.Chart(df).mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, size=22)
            .encode(x=alt.X(f"{x}:N", title=None, axis=alt.Axis(labelAngle=0, labelLimit=180)),
                    xOffset=alt.XOffset(f"{color_field}:N"),
                    y=alt.Y(f"{y}:Q", title=y_title, axis=alt.Axis(format=y_format, grid=True, gridOpacity=0.3)),
                    color=color_for(domain, color_field, color_field.replace("_", " ")),
                    tooltip=tooltip)
            .properties(height=260))


def lines(df: pd.DataFrame, x: str, y: str, color_field: str | None, domain: list[str] | None, y_title: str,
          tooltip: list[str], y_format: str = ",.2f", sum_y: bool = False) -> alt.Chart:
    y_field = f"sum({y})" if sum_y else f"{y}:Q"          # sum_y: several mart rows share an x value
    enc = {"x": alt.X(f"{x}:T", title=None),
           "y": alt.Y(y_field, title=y_title, axis=alt.Axis(format=y_format, grid=True, gridOpacity=0.3)),
           "tooltip": tooltip}
    if color_field:
        enc["color"] = color_for(domain, color_field, color_field.replace("_", " "))
    mark = alt.Chart(df).mark_line(strokeWidth=2, color=SEQ, point=alt.OverlayMarkDef(size=40, filled=True))
    return mark.encode(**enc).properties(height=260)
