# UNUSED BY THE APP: Legacy one-off embedding inspection script; no project code imports it.
# It points to an encoding under the old FaceAttendance-System-Final project path.

import numpy as np

# Load a saved profile embedding from your files folder
saved_embedding = np.load("/Users/dhananjay/Documents/Programming /B.Tech ABES/3rd year/BTechABES/MiniProject/FaceAttendance-System-Final/static/uploads/encodings/kdhan_encoding.npy")

# Output the dimension
print(f"The stored biometric vector is {saved_embedding.shape[0]}-dimensional.")
