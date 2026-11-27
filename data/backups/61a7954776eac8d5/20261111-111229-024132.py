import random

# Tetris game implementation
class Tetris:
    def __init__(self, width=10, height=20):
        self.width = width
        self.height = height
        self.board = [[0 for _ in range(width)] for _ in range(height)]
        self.current_piece = None
        self.next_piece = None
        self.score = 0
        self.game_over = False

    def get_piece(self):
        """Generate a random tetromino piece"""
        pieces = [
            [[1, 1, 1, 1]],  # I piece
            [[1, 1, 1, 1]],  # O piece
            [[1, 1, 1, 1]],  # T piece
            [[1, 1, 1, 1]],  # S piece
            [[1, 1, 1, 1]],  # Z piece
            [[1,  1, 1, 1]],  # J piece
            [[1, 1, 1, 1]]    # L piece
        ]
        return pieces[random.randint(0, len(pieces) - 1)]

    def reset(self):
        """Reset the game state"""
        self.board = [[0 for _ in range(self.width)] for _ in range(self.height)]
        self.current_piece = self.get_piece()
        self.next_piece = self.get_piece()
        self.score = 0
        self.game_over = False

    def is_valid_move(self, piece, x, y):
        """Check if placing a piece at (x, y) is valid"""
        for row in range(len(piece)):
            for col in range(len(piece[0])):
                if piece[row][col]:
                    if (x + col < 0 or x + col >= self.width or 
                        y + row >= self.height or 
                        self.board[y + row][x + col]):
                        return False
        return True

    def place_piece(self, piece, x, y):
        """Place the current piece on the board"""
        for row in range(len(piece)):
            for col in range(len(piece[0])):
                if piece[row][col]:
                    self.board[y + row][x + col] = 1

    def clear_rows(self):
        """Clear completed rows and update score"""
        rows_cleared = 0
        new_board = [[0 for _ in range(self.width)] for _ in range(self.height)]
        
        for row in range(self.height):
            if all(self.board[row][col] for col in range(self.width)):
                rows_cleared += 1
            else:
                for col in range(self.width):
                    new_board[row][col] = self.board[row][col]
        
        self.board = new_board
        self.score += rows_cleared * 100

    def move_down(self):
        """Move the current piece down"""
        if not self.current_piece:
            return False
        if not self.is_valid_move(self.current_piece, self.current_piece[0][0], self.current_piece[0][1] + 1):
            self.place_piece(self.current_piece, self.current_piece[0][0], self.current_piece[0][1])
            self.clear_rows()
            self.current_piece = self.next_piece
            self.next_piece = self.get_piece()
            if not self.is_valid_move(self.current_piece, self.current_piece[0][0], 0):
                self.game_over = True
            return False
        self.current_piece[0][1] +=  1
        return True