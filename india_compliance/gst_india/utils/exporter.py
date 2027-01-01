from enum import Enum
from io import BytesIO

import frappe
import openpyxl
from frappe.desk.utils import provide_binary_file
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

# Shared cell-fill palette for every GST-returns Excel export.
COLOR_PALLATE = frappe._dict(
    {
        "dark_gray": "d9d9d9",
        "light_gray": "f2f2f2",
        "dark_pink": "e6b9b8",
        "light_pink": "f2dcdb",
        "sky_blue": "c6d9f1",
        "light_blue": "dce6f2",
        "green": "d7e4bd",
        "light_green": "ebf1de",
    }
)

# Shared number formats for GST-returns Excel exports.
AMOUNT_FORMAT = "#,##0.00"
DATE_FORMAT = "dd-mmm-yy"
PERCENT_FORMAT = "0.00"


class ExcelWidth(Enum):
    XS = 10
    SM = 15
    MD = 20  # Default
    LG = 25
    XL = 30
    XXL = 35


class ExcelExporter:
    def __init__(self, file=None):
        if file:
            self.wb = openpyxl.load_workbook(file, read_only=False, keep_links=False)
            self.is_created = False

        else:
            self.wb = openpyxl.Workbook()
            self.is_created = True

    def create_sheet(self, **kwargs):
        """
        create worksheet
        :param sheet_name - name for the worksheet
        :param filters - A data dictionary to added in sheet
        :param merged_headers - A dict of List
            @example: {
                'label': [column1, colum2]
            }
        :param headers: A List of dictionary (cell properties will be optional)
        :param data: A list of dictionary to append data to sheet
        """

        Worksheet().create(workbook=self.wb, **kwargs)

    def insert_data(self, **kwargs):
        """
        insert data in worksheet
        :param sheet_name - name for the worksheet
        :param headers: A List of dictionary (cell properties will be optional)
        :param data: A list of dictionary to append data to sheet
        :param start_row: Row number to start inserting data
        :param start_column: Column number to start inserting data
        """
        Worksheet().insert_data(workbook=self.wb, **kwargs)

    def save_workbook(self, file_name=None):
        """Save workbook"""
        self.wb.calculation.fullCalcOnLoad = True

        if file_name:
            self.wb.save(file_name)
            return self.wb

        xlsx_file = BytesIO()
        self.wb.save(xlsx_file)
        return xlsx_file

    def remove_sheet(self, sheet_name):
        """Remove worksheet"""
        if sheet_name in self.wb.sheetnames:
            self.wb.remove(self.wb[sheet_name])

    def export(self, file_name):
        # write out response as a xlsx type
        xlsx_file = self.save_workbook()
        provide_binary_file(
            file_name,
            "xlsx",
            xlsx_file.getvalue(),
        )

    def has_sheet(self, sheet_name):
        """Check if a sheet exists in the workbook"""
        return sheet_name in self.wb.sheetnames

    @property
    def is_loaded(self):
        """Check if the workbook is loaded from a file"""
        return not self.is_created


class Worksheet:
    data_format = frappe._dict(
        {
            "font_family": "Calibri",
            "font_size": 9,
            "bold": False,
            "horizontal": "general",
            "number_format": "General",
            "height": 20,
            "vertical": "center",
            "wrap_text": False,
        }
    )
    filter_format = data_format.copy().update({"bg_color": None, "bold": True})
    header_format = frappe._dict(
        {
            "font_family": "Calibri",
            "font_size": 9,
            "bold": True,
            "horizontal": "center",
            "number_format": "General",
            "width": 20,
            "height": 30,
            "vertical": "center",
            "wrap_text": True,
        }
    )
    default_styles = frappe._dict(
        {
            "is_header": "header_format",
            "is_total": "header_format",
            "is_data": "data_format",
            "is_filter": "filter_format",
        }
    )

    def __init__(self):
        self.row_dimension = 1
        self.column_dimension = 1

    def create(
        self,
        workbook,
        sheet_name,
        headers,
        data,
        filters=None,
        merged_headers=None,
        add_totals=True,
        default_data_format=None,
        default_header_format=None,
    ):
        """Create worksheet"""
        self.headers = headers

        if default_data_format:
            self.data_format.update(default_data_format)

        if default_header_format:
            self.header_format.update(default_header_format)

        self.ws = workbook.create_sheet(sheet_name)
        self.add_data(filters, is_filter=True)
        self.add_merged_header(merged_headers)
        self.add_data(headers, is_header=True)
        self.add_data(data, is_data=True)

        if data and add_totals:
            self.add_data(self.get_totals(), is_total=True)

        if data:
            self.apply_conditional_formatting(add_totals)

    def insert_data(
        self,
        workbook,
        sheet_name,
        headers,
        data,
        start_row=1,
        start_column=1,
    ):
        sheet = workbook[sheet_name]

        for i, row in enumerate(data, start_row):
            for j, header in enumerate(headers, start_column):
                fieldname, transform = header.get("fieldname"), header.get("transform")
                value = row.get(fieldname)

                if transform:
                    value = transform(value, row)

                sheet.cell(row=i, column=j, value="" if value is None else value)

    def add_data(self, data, **kwargs):
        if not data:
            return

        if kwargs.get("is_data"):
            self.data_row = self.row_dimension

        for row in self.parse_data(data):
            for idx, val in enumerate(row, 1):
                cell = self.ws.cell(row=self.row_dimension, column=idx)
                self.apply_format(row=self.row_dimension, column=idx, **kwargs)
                cell.value = val
                # saved text starting with "=" stays text; only the total row is meant as formulas
                if isinstance(val, str) and cell.data_type == "f" and not kwargs.get("is_total"):
                    cell.data_type = "s"

            self.row_dimension += 1

    def add_merged_header(self, merged_headers):
        if not merged_headers:
            return

        for key, value in merged_headers.items():
            merge_from_idx = self.get_column_index(value[0])
            merge_to_idx = self.get_column_index(value[1])

            cell_range = self.get_range(
                start_row=self.row_dimension,
                start_column=merge_from_idx,
                end_row=self.row_dimension,
                end_column=merge_to_idx,
            )

            self.ws.cell(row=self.row_dimension, column=merge_from_idx).value = key

            self.ws.merge_cells(cell_range)

            self.apply_format(
                row=self.row_dimension,
                column=merge_from_idx,
                is_header=True,
            )

        self.row_dimension += 1

    def get_totals(self):
        """build total row array of fields to be calculated"""
        total_row = []

        for idx, column in enumerate(self.headers, 1):
            if idx == 1:
                total_row.append("Totals")
            elif column.get("fieldtype") in ("Float", "Int"):
                cell_range = self.get_range(self.data_row, idx, self.ws.max_row, idx)
                total_row.append(f"=SUM({cell_range})")
            else:
                total_row.append("")

        return total_row

    def apply_format(self, row, column, **kwargs):
        """Get style if defined or apply default format to the cell"""

        key, value = kwargs.popitem()
        if not value:
            return

        # get default style
        style_name = self.default_styles.get(key)
        style = getattr(self, style_name).copy()

        # update custom style
        header = kwargs.get("header") or self.headers[column - 1]
        custom_styles = header.get(style_name)
        if custom_styles:
            style.update(custom_styles)

        if key == "is_total":
            style.update(
                {
                    "horizontal": self.data_format.horizontal,
                    "height": self.data_format.height,
                }
            )

        self.apply_style(row, column, style)

    def apply_style(self, row, column, style):
        """Apply style to cell"""

        cell = self.ws.cell(row=row, column=column)
        cell.font = Font(name=style.font_family, size=style.font_size, bold=style.bold)
        cell.alignment = Alignment(
            horizontal=style.horizontal,
            vertical=style.vertical,
            wrap_text=style.wrap_text,
        )
        cell.number_format = style.number_format

        if style.bg_color:
            cell.fill = PatternFill(fill_type="solid", fgColor=style.bg_color)

        if style.get("width"):
            self.ws.column_dimensions[get_column_letter(column)].width = style.width

        self.ws.row_dimensions[row].height = style.height

    def apply_conditional_formatting(self, has_totals):
        """Apply conditional formatting to data based on comparable fields as defined in headers"""

        for row in self.headers:
            if not (compare_field := row.get("compare_with")):
                continue

            column = get_column_letter(self.get_column_index(row["fieldname"]))
            compare_column = get_column_letter(self.get_column_index(compare_field))

            # eg formula used: IF(ISBLANK(H6), FALSE, H6<>R6)
            formula = f"IF(ISBLANK({column}{self.data_row}), FALSE, {column}{self.data_row}<>{compare_column}{self.data_row})"

            cell_range = self.get_range(
                start_row=self.data_row,
                start_column=column,
                end_row=self.ws.max_row - has_totals,
                end_column=column,
            )

            self.ws.conditional_formatting.add(
                cell_range,
                FormulaRule(
                    formula=[formula],
                    stopIfTrue=True,
                    font=Font(
                        name=self.data_format.get("font_family"),
                        size=self.data_format.get("font_size"),
                        bold=True,
                        color="FF0000",
                    ),
                ),
            )

    def parse_data(self, data):
        """Convert data to List of Lists"""
        out = []

        if isinstance(data, dict):
            for key, value in data.items():
                # eg: {"fieldname": "value"} => ["fieldname", "value"]. for filters.
                out.append([key, value])

        elif isinstance(data, list):
            # eg: ["value1", "value2"] => ["value1", "value2"]. for totals.
            if isinstance(data[0], str):
                return [data]

            for row in data:
                # eg: [{"label": "value1"}] => "value1". for headers.
                if row.get("label"):
                    out.append(row.get("label"))
                else:
                    # eg: [{"fieldname1": "value1", "fieldname2": "value2"}] => ["value1", "value2"]. for data.
                    out.append([row.get(field["fieldname"]) for field in self.headers])

            if row.get("label"):
                return [out]

        return out

    def get_range(self, start_row, start_column, end_row, end_column, freeze=False):
        """
        Get range of cells
        parameters:
            start_row (int): row number of the first cell
            start_column (int | string): column number / letter of the first cell
            end_row (int): row number of the last cell
            end_column (int | string): column number / letter of the last cell
            freeze (bool): freeze the range

        returns:
            string: range of cells eg: A1:B2
        """

        if isinstance(start_column, int):
            start_column = get_column_letter(start_column)

        if isinstance(end_column, int):
            end_column = get_column_letter(end_column)

        if freeze:
            return f"${start_column}${start_row}:${end_column}${end_row}"

        return f"{start_column}{start_row}:{end_column}{end_row}"

    def get_column_index(self, column_name):
        """Get column index / position from column name"""

        for idx, field in enumerate(self.headers, 1):
            if field["fieldname"] == column_name:
                return idx
